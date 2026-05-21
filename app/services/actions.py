import re
import json
from datetime import datetime
from app.models.db import AsyncSessionLocal
from app.models.database import Case, CaseMemory, Reminder, MemoryType, ReminderType, CaseStatus
from sqlalchemy import select
import logging

logger = logging.getLogger(__name__)


def extract_actions(text: str) -> tuple[str, list[dict]]:
    pattern = r"<ACTION>(.*?)</ACTION>"
    matches = re.findall(pattern, text, re.DOTALL)
    clean_text = re.sub(pattern, "", text, flags=re.DOTALL).strip()
    actions = []
    for match in matches:
        try:
            actions.append(json.loads(match.strip()))
        except json.JSONDecodeError:
            logger.warning(f"Could not parse action JSON: {match}")
    return clean_text, actions


async def _find_case(db, user_id: int, case_title: str) -> Case | None:
    """Find a case by fuzzy title match for a given user."""
    result = await db.execute(
        select(Case).where(
            Case.user_id == user_id,
            Case.title.ilike(f"%{case_title}%"),
        )
    )
    return result.scalars().first()


async def execute_actions(user_id: int, actions: list[dict], telegram_id: str = None) -> list[str]:
    confirmations = []
    from app.services.calendar import sync_case_to_calendar

    async with AsyncSessionLocal() as db:
        for action in actions:
            a_type = action.get("action")

            # ── CREATE CASE ──────────────────────────────────────────────
            if a_type == "create_case":
                existing = await db.execute(
                    select(Case).where(
                        Case.user_id == user_id,
                        Case.title == action.get("title"),
                    )
                )
                if existing.scalars().first():
                    continue

                next_date = None
                if action.get("next_date"):
                    try:
                        next_date = datetime.strptime(action["next_date"], "%Y-%m-%d")
                    except ValueError:
                        pass

                case = Case(
                    user_id=user_id,
                    title=action.get("title", "Untitled Case"),
                    case_number=action.get("case_number"),
                    court=action.get("court"),
                    client_name=action.get("client_name"),
                    status=CaseStatus.ACTIVE,
                    next_date=next_date,
                )
                db.add(case)
                await db.flush()
                confirmations.append(f"✅ Case *{case.title}* created.")

            # ── UPDATE CASE ──────────────────────────────────────────────
            elif a_type == "update_case":
                case = await _find_case(db, user_id, action.get("case_title", ""))
                if not case:
                    confirmations.append(f"⚠️ Could not find case: *{action.get('case_title')}*")
                    continue

                changed = []

                if action.get("next_date"):
                    try:
                        case.next_date = datetime.strptime(action["next_date"], "%Y-%m-%d")
                        changed.append(f"next date → {case.next_date.strftime('%d %B %Y')}")
                    except ValueError:
                        pass

                if action.get("court"):
                    case.court = action["court"]
                    changed.append(f"court → {case.court}")

                if action.get("case_number"):
                    case.case_number = action["case_number"]
                    changed.append(f"case number → {case.case_number}")

                if action.get("client_name"):
                    case.client_name = action["client_name"]
                    changed.append(f"client → {case.client_name}")

                if action.get("client_email"):
                    case.client_email = action["client_email"]
                    changed.append(f"client email → {case.client_email}")

                if action.get("status"):
                    status_map = {
                        "active": CaseStatus.ACTIVE,
                        "adjourned": CaseStatus.ADJOURNED,
                        "concluded": CaseStatus.CONCLUDED,
                        "stayed": CaseStatus.STAYED,
                    }
                    new_status = status_map.get(action["status"].lower())
                    if new_status:
                        case.status = new_status
                        changed.append(f"status → {action['status']}")

                if changed:
                    confirmations.append(f"✏️ *{case.title}* updated: {', '.join(changed)}.")
                else:
                    confirmations.append(f"ℹ️ No changes made to *{case.title}*.")

            # ── CLOSE CASE ───────────────────────────────────────────────
            elif a_type == "close_case":
                case = await _find_case(db, user_id, action.get("case_title", ""))
                if not case:
                    confirmations.append(f"⚠️ Could not find case: *{action.get('case_title')}*")
                    continue

                case.status = CaseStatus.CONCLUDED

                # Store outcome as a memory
                outcome = action.get("outcome", "Case concluded.")
                memory = CaseMemory(
                    case_id=case.id,
                    memory_type=MemoryType.SYSTEM,
                    content=f"[CASE CLOSED] {outcome}",
                )
                db.add(memory)

                # Mark all pending reminders as done
                reminders_result = await db.execute(
                    select(Reminder).where(
                        Reminder.case_id == case.id,
                        Reminder.is_done == False,
                    )
                )
                pending = reminders_result.scalars().all()
                for r in pending:
                    r.is_done = True

                confirmations.append(
                    f"📁 Case *{case.title}* closed.\n"
                    f"Outcome recorded: _{outcome}_\n"
                    f"{len(pending)} reminder(s) cleared."
                )

            # ── SET REMINDER ─────────────────────────────────────────────
            elif a_type == "set_reminder":
                case = await _find_case(db, user_id, action.get("case_title", ""))

                try:
                    due_date = datetime.strptime(action["due_date"], "%Y-%m-%d")
                except (ValueError, KeyError):
                    continue

                r_type_map = {
                    "court_date": ReminderType.COURT_DATE,
                    "motion_deadline": ReminderType.MOTION_DEADLINE,
                    "filing_deadline": ReminderType.FILING_DEADLINE,
                    "custom": ReminderType.CUSTOM,
                }
                r_type = r_type_map.get(action.get("reminder_type", "custom"), ReminderType.CUSTOM)

                reminder = Reminder(
                    user_id=user_id,
                    case_id=case.id if case else None,
                    reminder_type=r_type,
                    title=action.get("title", "Reminder"),
                    due_date=due_date,
                )
                db.add(reminder)
                await db.flush()

                if case and r_type == ReminderType.COURT_DATE:
                    case.next_date = due_date

                await db.commit()

                cal_confirmation = ""
                if telegram_id and case:
                    event_id = await sync_case_to_calendar(telegram_id, case, reminder)
                    if event_id:
                        cal_confirmation = " 📅 Added to Google Calendar."

                confirmations.append(
                    f"🗓 Reminder set: *{action.get('title')}* on {due_date.strftime('%d %B %Y')}.{cal_confirmation}"
                )
                continue  # already committed

        await db.commit()

    return confirmations


async def store_memory(case_id: int, content: str, memory_type: MemoryType = MemoryType.DEBRIEF):
    async with AsyncSessionLocal() as db:
        memory = CaseMemory(
            case_id=case_id,
            content=content,
            memory_type=memory_type,
        )
        db.add(memory)
        await db.commit()
