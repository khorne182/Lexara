from fastapi import FastAPI, Request, HTTPException, Query
from fastapi.responses import HTMLResponse, FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import List, Optional
from datetime import datetime
import logging
import os

from app.models.db import AsyncSessionLocal
from app.models.database import User, Case, CaseMemory, Reminder, UsageLog, EventType, CaseStatus, ReminderType, MemoryType
from sqlalchemy import select

logger = logging.getLogger(__name__)

app = FastAPI(title="Lexara", description="Legal Practice Assistant API")

# Add CORS Middleware to support development tools
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Set by main.py after bot is initialized
_bot = None

def set_bot(bot):
    global _bot
    _bot = bot


# ── Pydantic Schemas ──────────────────────────────────────────

class UserCreate(BaseModel):
    telegram_id: str
    full_name: str
    email: Optional[str] = None

class CaseCreate(BaseModel):
    title: str
    case_number: Optional[str] = None
    court: Optional[str] = None
    client_name: Optional[str] = None
    client_email: Optional[str] = None
    status: Optional[str] = "active"
    next_date: Optional[str] = None  # YYYY-MM-DD format

class CaseUpdate(BaseModel):
    title: Optional[str] = None
    case_number: Optional[str] = None
    court: Optional[str] = None
    client_name: Optional[str] = None
    client_email: Optional[str] = None
    status: Optional[str] = None
    next_date: Optional[str] = None  # YYYY-MM-DD format

class MemoryCreate(BaseModel):
    memory_type: str
    content: str

class ReminderCreate(BaseModel):
    case_id: Optional[int] = None
    reminder_type: str
    title: str
    due_date: str  # YYYY-MM-DD format
    notes: Optional[str] = None

class ChatPayload(BaseModel):
    user_id: int
    message: str
    history: List[dict]


# ── Helper functions ──────────────────────────────────────────

async def _find_case_by_mention(db, user_id: int, text: str) -> Case | None:
    """Helper to associate messages with active cases by title/number/client name."""
    result = await db.execute(
        select(Case).where(Case.user_id == user_id, Case.status == CaseStatus.ACTIVE)
    )
    cases = result.scalars().all()
    text_lower = text.lower()
    for case in cases:
        if case.title and case.title.lower() in text_lower:
            return case
        if case.case_number and case.case_number.lower() in text_lower:
            return case
        if case.client_name and case.client_name.lower() in text_lower:
            return case
    return None


# ── REST API Routes ───────────────────────────────────────────

@app.get("/health")
async def health():
    return {"status": "ok", "service": "lexara"}


@app.get("/api/users")
async def get_users():
    async with AsyncSessionLocal() as db:
        result = await db.execute(select(User).order_by(User.id.asc()))
        users = result.scalars().all()
        return [
            {
                "id": u.id,
                "telegram_id": u.telegram_id,
                "full_name": u.full_name,
                "email": u.email,
                "onboarded": u.onboarded,
            }
            for u in users
        ]


@app.post("/api/users")
async def create_user(user: UserCreate):
    async with AsyncSessionLocal() as db:
        # Check if already exists
        existing = await db.execute(select(User).where(User.telegram_id == user.telegram_id))
        if existing.scalars().first():
            raise HTTPException(status_code=400, detail="User with this Telegram ID already exists")

        new_user = User(
            telegram_id=user.telegram_id,
            full_name=user.full_name,
            email=user.email,
            onboarded=True  # Created via web interface, so bypass bot onboarding
        )
        db.add(new_user)
        await db.commit()
        await db.refresh(new_user)
        return {
            "id": new_user.id,
            "telegram_id": new_user.telegram_id,
            "full_name": new_user.full_name,
            "email": new_user.email,
            "onboarded": new_user.onboarded
        }


@app.get("/api/cases")
async def get_cases(user_id: int):
    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(Case).where(Case.user_id == user_id).order_by(Case.updated_at.desc())
        )
        cases = result.scalars().all()
        return [
            {
                "id": c.id,
                "user_id": c.user_id,
                "title": c.title,
                "case_number": c.case_number,
                "court": c.court,
                "client_name": c.client_name,
                "client_email": c.client_email,
                "status": c.status.value if c.status else "active",
                "next_date": c.next_date.isoformat() if c.next_date else None,
                "created_at": c.created_at.isoformat() if c.created_at else None,
                "updated_at": c.updated_at.isoformat() if c.updated_at else None,
            }
            for c in cases
        ]


@app.post("/api/cases")
async def create_case(user_id: int, payload: CaseCreate):
    async with AsyncSessionLocal() as db:
        # Parse next_date
        next_date_val = None
        if payload.next_date:
            try:
                next_date_val = datetime.strptime(payload.next_date, "%Y-%m-%d")
            except ValueError:
                raise HTTPException(status_code=400, detail="Invalid date format. Expected YYYY-MM-DD")

        # Map status string to enum
        status_map = {
            "active": CaseStatus.ACTIVE,
            "adjourned": CaseStatus.ADJOURNED,
            "concluded": CaseStatus.CONCLUDED,
            "stayed": CaseStatus.STAYED,
        }
        status_val = status_map.get(payload.status.lower(), CaseStatus.ACTIVE)

        new_case = Case(
            user_id=user_id,
            title=payload.title,
            case_number=payload.case_number,
            court=payload.court,
            client_name=payload.client_name,
            client_email=payload.client_email,
            status=status_val,
            next_date=next_date_val
        )
        db.add(new_case)
        
        # Log case created event
        from app.services.metrics import log_event
        await db.flush()
        await log_event(user_id, EventType.CASE_CREATED, case_id=new_case.id)
        
        await db.commit()
        await db.refresh(new_case)

        return {
            "id": new_case.id,
            "title": new_case.title,
            "status": new_case.status.value
        }


@app.put("/api/cases/{case_id}")
async def update_case(case_id: int, payload: CaseUpdate):
    async with AsyncSessionLocal() as db:
        result = await db.execute(select(Case).where(Case.id == case_id))
        case = result.scalars().first()
        if not case:
            raise HTTPException(status_code=404, detail="Case not found")

        if payload.title is not None:
            case.title = payload.title
        if payload.case_number is not None:
            case.case_number = payload.case_number
        if payload.court is not None:
            case.court = payload.court
        if payload.client_name is not None:
            case.client_name = payload.client_name
        if payload.client_email is not None:
            case.client_email = payload.client_email
            
        if payload.status is not None:
            status_map = {
                "active": CaseStatus.ACTIVE,
                "adjourned": CaseStatus.ADJOURNED,
                "concluded": CaseStatus.CONCLUDED,
                "stayed": CaseStatus.STAYED,
            }
            new_status = status_map.get(payload.status.lower())
            if new_status:
                case.status = new_status
                if new_status == CaseStatus.CONCLUDED:
                    # Log case closed event
                    from app.services.metrics import log_event
                    await log_event(case.user_id, EventType.CASE_CLOSED, case_id=case.id)

        if payload.next_date is not None:
            if payload.next_date == "":
                case.next_date = None
            else:
                try:
                    case.next_date = datetime.strptime(payload.next_date, "%Y-%m-%d")
                except ValueError:
                    raise HTTPException(status_code=400, detail="Invalid date format. Expected YYYY-MM-DD")

        # Log case updated event
        from app.services.metrics import log_event
        await log_event(case.user_id, EventType.CASE_UPDATED, case_id=case.id)

        await db.commit()
        return {"id": case.id, "title": case.title, "status": case.status.value}


@app.delete("/api/cases/{case_id}")
async def delete_case(case_id: int):
    async with AsyncSessionLocal() as db:
        result = await db.execute(select(Case).where(Case.id == case_id))
        case = result.scalars().first()
        if not case:
            raise HTTPException(status_code=404, detail="Case not found")
        
        await db.delete(case)
        await db.commit()
        return {"status": "success", "message": f"Case {case_id} deleted"}


@app.get("/api/cases/{case_id}/memories")
async def get_case_memories(case_id: int):
    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(CaseMemory).where(CaseMemory.case_id == case_id).order_by(CaseMemory.created_at.desc())
        )
        memories = result.scalars().all()
        return [
            {
                "id": m.id,
                "case_id": m.case_id,
                "memory_type": m.memory_type.value,
                "content": m.content,
                "created_at": m.created_at.isoformat() if m.created_at else None,
            }
            for m in memories
        ]


@app.post("/api/cases/{case_id}/memories")
async def create_case_memory(case_id: int, payload: MemoryCreate):
    async with AsyncSessionLocal() as db:
        # Check case exists
        case_res = await db.execute(select(Case).where(Case.id == case_id))
        case = case_res.scalars().first()
        if not case:
            raise HTTPException(status_code=404, detail="Case not found")

        m_type_map = {
            "debrief": MemoryType.DEBRIEF,
            "voice_note": MemoryType.VOICE_NOTE,
            "file": MemoryType.FILE,
            "manual": MemoryType.MANUAL,
            "system": MemoryType.SYSTEM
        }
        m_type = m_type_map.get(payload.memory_type.lower(), MemoryType.MANUAL)

        new_memory = CaseMemory(
            case_id=case_id,
            memory_type=m_type,
            content=payload.content
        )
        db.add(new_memory)
        await db.commit()
        await db.refresh(new_memory)
        return {
            "id": new_memory.id,
            "case_id": new_memory.case_id,
            "content": new_memory.content,
            "memory_type": new_memory.memory_type.value
        }


@app.get("/api/reminders")
async def get_reminders(user_id: int):
    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(Reminder).where(Reminder.user_id == user_id).order_by(Reminder.due_date.asc())
        )
        reminders = result.scalars().all()
        return [
            {
                "id": r.id,
                "user_id": r.user_id,
                "case_id": r.case_id,
                "reminder_type": r.reminder_type.value if r.reminder_type else "custom",
                "title": r.title,
                "due_date": r.due_date.isoformat() if r.due_date else None,
                "notes": r.notes,
                "is_done": r.is_done,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in reminders
        ]


@app.post("/api/reminders")
async def create_reminder(user_id: int, payload: ReminderCreate):
    async with AsyncSessionLocal() as db:
        # Parse due_date
        try:
            due_date_val = datetime.strptime(payload.due_date, "%Y-%m-%d")
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid date format. Expected YYYY-MM-DD")

        # Map type string to enum
        r_type_map = {
            "court_date": ReminderType.COURT_DATE,
            "motion_deadline": ReminderType.MOTION_DEADLINE,
            "filing_deadline": ReminderType.FILING_DEADLINE,
            "custom": ReminderType.CUSTOM,
        }
        r_type = r_type_map.get(payload.reminder_type.lower(), ReminderType.CUSTOM)

        new_reminder = Reminder(
            user_id=user_id,
            case_id=payload.case_id,
            reminder_type=r_type,
            title=payload.title,
            due_date=due_date_val,
            notes=payload.notes
        )
        db.add(new_reminder)

        # Update case next_date if it's a court date reminder
        if payload.case_id and r_type == ReminderType.COURT_DATE:
            case_res = await db.execute(select(Case).where(Case.id == payload.case_id))
            case = case_res.scalars().first()
            if case:
                case.next_date = due_date_val

        await db.commit()
        await db.refresh(new_reminder)
        return {
            "id": new_reminder.id,
            "title": new_reminder.title,
            "is_done": new_reminder.is_done
        }


@app.patch("/api/reminders/{reminder_id}/toggle")
async def toggle_reminder(reminder_id: int, is_done: bool):
    async with AsyncSessionLocal() as db:
        result = await db.execute(select(Reminder).where(Reminder.id == reminder_id))
        reminder = result.scalars().first()
        if not reminder:
            raise HTTPException(status_code=404, detail="Reminder not found")

        reminder.is_done = is_done
        await db.commit()
        return {"id": reminder.id, "title": reminder.title, "is_done": reminder.is_done}


@app.delete("/api/reminders/{reminder_id}")
async def delete_reminder(reminder_id: int):
    async with AsyncSessionLocal() as db:
        result = await db.execute(select(Reminder).where(Reminder.id == reminder_id))
        reminder = result.scalars().first()
        if not reminder:
            raise HTTPException(status_code=404, detail="Reminder not found")

        await db.delete(reminder)
        await db.commit()
        return {"status": "success", "message": f"Reminder {reminder_id} deleted"}


@app.get("/api/oauth-status")
async def oauth_status(user_id: int):
    async with AsyncSessionLocal() as db:
        result = await db.execute(select(User).where(User.id == user_id))
        user = result.scalars().first()
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        from app.services.gmail import is_gmail_connected, get_auth_url
        connected = is_gmail_connected(user)
        auth_url = await get_auth_url(telegram_id=user.telegram_id)
        return {"connected": connected, "url": auth_url}


@app.get("/api/metrics")
async def api_metrics(user_id: int):
    from app.services.metrics import get_user_stats
    stats = await get_user_stats(user_id, days=30)
    
    # Also fetch recent usage logs
    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(UsageLog)
            .where(UsageLog.user_id == user_id)
            .order_by(UsageLog.created_at.desc())
            .limit(50)
        )
        logs = result.scalars().all()
        
        logs_list = [
            {
                "id": l.id,
                "event_type": l.event_type.value,
                "tokens_used": l.tokens_used,
                "model": l.model,
                "case_id": l.case_id,
                "meta": l.meta,
                "created_at": l.created_at.isoformat() if l.created_at else None,
            }
            for l in logs
        ]
        
    stats["logs"] = logs_list
    return stats


@app.post("/api/chat")
async def api_chat(payload: ChatPayload):
    from app.services.ai import chat
    from app.services.actions import extract_actions, execute_actions, store_memory
    from app.services.metrics import log_event
    
    # Get user to verify they exist
    async with AsyncSessionLocal() as db:
        result = await db.execute(select(User).where(User.id == payload.user_id))
        user = result.scalars().first()
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
            
    # Call chat service
    reply, updated_history, tokens = await chat(payload.user_id, payload.message, payload.history)
    
    # Log usage event
    await log_event(payload.user_id, EventType.MESSAGE, tokens_used=tokens, model="gpt-4o-mini")
    
    # Parse and execute any actions
    clean_reply, actions = extract_actions(reply)
    confirmations = await execute_actions(payload.user_id, actions, telegram_id=user.telegram_id)
    
    # Check debrief keywords to save to memory
    debrief_keywords = ["adjourned", "judgment", "ruling", "hearing", "court", "filed", "motion", "settled"]
    if any(kw in payload.message.lower() for kw in debrief_keywords):
        case = await _find_case_by_mention(db, payload.user_id, payload.message)
        if case:
            await store_memory(case.id, payload.message, MemoryType.DEBRIEF)
            confirmations.append(f"✅ Debrief saved to case memory: *{case.title}*")
            
    return {
        "reply": clean_reply,
        "history": updated_history,
        "actions": actions,
        "confirmations": confirmations
    }


# ── Google OAuth Callback ─────────────────────────────────────

@app.get("/auth/gmail/callback")
async def gmail_callback(request: Request, code: str, state: str):
    """Google OAuth callback. state = telegram_id."""
    logger.info(f"OAuth callback: telegram_id={state}")
    try:
        credentials = await exchange_code(telegram_id=state, code=code)
        await save_tokens(telegram_id=state, credentials=credentials)

        # Notify the user in Telegram
        if _bot:
            try:
                # Check if user is mid-onboarding
                async with AsyncSessionLocal() as db:
                    result = await db.execute(select(User).where(User.telegram_id == state))
                    user = result.scalars().first()
                    is_onboarding = user and not user.onboarded

                if is_onboarding:
                    msg = (
                        "✅ *Google account connected successfully!*\n\n"
                        "Tap *I've Connected Google* in the previous message to continue setup."
                    )
                else:
                    msg = (
                        "✅ *Google Account Connected!*\n\n"
                        "I can now:\n"
                        "• 📧 Send emails to your clients via Gmail\n"
                        "• 📅 Add court dates to your Google Calendar\n\n"
                        "You're all set. Tell me about a case to get started."
                    )

                await _bot.send_message(
                    chat_id=state,
                    text=msg,
                    parse_mode="Markdown",
                )
            except Exception as e:
                logger.warning(f"Could not send Telegram confirmation: {e}")

        return HTMLResponse(content="""
            <html>
            <body style="font-family:sans-serif;text-align:center;padding:60px;background:#f9f9f9;">
                <h2 style="color:#2e7d32;">✅ Google Account Connected!</h2>
                <p>You can close this tab and return to the dashboard / Telegram.</p>
                <p>Lexara can now send emails and manage your Google Calendar.</p>
            </body>
            </html>
        """, status_code=200)

    except Exception as e:
        logger.error(f"OAuth error: {e}")
        return HTMLResponse(content=f"""
            <html>
            <body style="font-family:sans-serif;padding:40px;">
                <h2 style="color:#c62828;">❌ Error connecting Google</h2>
                <p><code>{str(e)}</code></p>
                <p>Please try connecting again in the dashboard or Telegram.</p>
            </body>
            </html>
        """, status_code=400)


# ── Static SPA Serving ────────────────────────────────────────

# Mount static folder
app.mount("/static", StaticFiles(directory="app/static"), name="static")

@app.get("/")
async def read_index():
    return FileResponse("app/static/index.html")

