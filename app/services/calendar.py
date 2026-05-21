import asyncio
from googleapiclient.discovery import build
from app.services.gmail import get_credentials
from app.models.db import AsyncSessionLocal
from app.models.database import Case, Reminder, ReminderType
from sqlalchemy import select
from datetime import datetime, timedelta
import logging

logger = logging.getLogger(__name__)


async def get_calendar_service(telegram_id: str):
    """Build and return an authenticated Calendar API service."""
    creds = await get_credentials(telegram_id)
    if not creds:
        logger.warning(f"No credentials found for {telegram_id} — Google not connected?")
        return None
    # build() is synchronous — run in thread to avoid blocking event loop
    service = await asyncio.to_thread(build, "calendar", "v3", credentials=creds)
    return service


async def create_calendar_event(
    telegram_id: str,
    title: str,
    date: datetime,
    description: str = "",
    location: str = "",
) -> str | None:
    """
    Create an event on the user's Google Calendar.
    Returns the event ID on success, None on failure.
    """
    service = await get_calendar_service(telegram_id)
    if not service:
        return None

    if date.hour == 0 and date.minute == 0:
        event = {
            "summary": title,
            "description": description,
            "location": location,
            "start": {"date": date.strftime("%Y-%m-%d")},
            "end": {"date": (date + timedelta(days=1)).strftime("%Y-%m-%d")},
            "reminders": {
                "useDefault": False,
                "overrides": [
                    {"method": "popup", "minutes": 24 * 60},
                    {"method": "popup", "minutes": 3 * 24 * 60},
                ],
            },
        }
    else:
        event = {
            "summary": title,
            "description": description,
            "location": location,
            "start": {"dateTime": date.isoformat(), "timeZone": "Africa/Lagos"},
            "end": {
                "dateTime": (date + timedelta(hours=1)).isoformat(),
                "timeZone": "Africa/Lagos",
            },
            "reminders": {
                "useDefault": False,
                "overrides": [
                    {"method": "popup", "minutes": 24 * 60},
                    {"method": "popup", "minutes": 3 * 24 * 60},
                ],
            },
        }

    try:
        # .execute() is blocking — run in thread
        created = await asyncio.to_thread(
            lambda: service.events().insert(calendarId="primary", body=event).execute()
        )
        logger.info(f"✅ Calendar event created: '{title}' (id={created.get('id')}) for {telegram_id}")
        return created.get("id")
    except Exception as e:
        logger.error(f"❌ Calendar event creation failed for {telegram_id}: {e}")
        return None


async def get_upcoming_events(telegram_id: str, days: int = 7) -> list[dict]:
    """Fetch upcoming calendar events for the next N days."""
    service = await get_calendar_service(telegram_id)
    if not service:
        return []

    now = datetime.utcnow()
    time_max = now + timedelta(days=days)

    try:
        result = await asyncio.to_thread(
            lambda: service.events().list(
                calendarId="primary",
                timeMin=now.isoformat() + "Z",
                timeMax=time_max.isoformat() + "Z",
                singleEvents=True,
                orderBy="startTime",
                maxResults=20,
            ).execute()
        )

        events = []
        for item in result.get("items", []):
            start = item["start"].get("dateTime") or item["start"].get("date")
            events.append({
                "id": item.get("id"),
                "title": item.get("summary", "Untitled"),
                "start": start,
                "description": item.get("description", ""),
                "location": item.get("location", ""),
            })
        return events
    except Exception as e:
        logger.error(f"Fetching calendar events failed for {telegram_id}: {e}")
        return []


async def sync_case_to_calendar(telegram_id: str, case: Case, reminder: Reminder) -> str | None:
    """Push a case reminder to Google Calendar. Returns the event ID."""
    if not reminder.due_date:
        logger.warning(f"sync_case_to_calendar called with no due_date for case {case.title}")
        return None

    type_labels = {
        ReminderType.COURT_DATE: "⚖️ Court Date",
        ReminderType.MOTION_DEADLINE: "📋 Motion Deadline",
        ReminderType.FILING_DEADLINE: "📁 Filing Deadline",
        ReminderType.CUSTOM: "📌 Reminder",
    }
    prefix = type_labels.get(reminder.reminder_type, "📌")
    title = f"{prefix} — {case.title}"
    description = (
        f"Case: {case.title}\n"
        f"Case No: {case.case_number or '—'}\n"
        f"Court: {case.court or '—'}\n"
        f"Client: {case.client_name or '—'}"
    )

    logger.info(f"Syncing to calendar: '{title}' on {reminder.due_date} for {telegram_id}")

    event_id = await create_calendar_event(
        telegram_id=telegram_id,
        title=title,
        date=reminder.due_date,
        description=description,
        location=case.court or "",
    )

    if not event_id:
        logger.warning(f"Calendar sync returned no event_id for '{title}'")

    return event_id
