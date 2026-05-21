import json
from datetime import datetime, timedelta
from app.models.db import AsyncSessionLocal
from app.models.database import UsageLog, EventType, User, Case
from sqlalchemy import select, func, and_
import logging

logger = logging.getLogger(__name__)


async def log_event(
    user_id: int,
    event_type: EventType,
    tokens_used: int = 0,
    model: str = None,
    case_id: int = None,
    meta: dict = None,
):
    """Record a usage event. Fire and forget — never raises."""
    try:
        async with AsyncSessionLocal() as db:
            entry = UsageLog(
                user_id=user_id,
                event_type=event_type,
                tokens_used=tokens_used,
                model=model,
                case_id=case_id,
                meta=json.dumps(meta) if meta else None,
            )
            db.add(entry)
            await db.commit()
    except Exception as e:
        logger.error(f"Failed to log event {event_type}: {e}")


async def get_user_stats(user_id: int, days: int = 30) -> dict:
    """Return usage stats for a single user over the last N days."""
    since = datetime.utcnow() - timedelta(days=days)

    async with AsyncSessionLocal() as db:
        # Total tokens
        token_result = await db.execute(
            select(func.sum(UsageLog.tokens_used)).where(
                and_(UsageLog.user_id == user_id, UsageLog.created_at >= since)
            )
        )
        total_tokens = token_result.scalar() or 0

        # Event counts by type
        counts_result = await db.execute(
            select(UsageLog.event_type, func.count(UsageLog.id))
            .where(and_(UsageLog.user_id == user_id, UsageLog.created_at >= since))
            .group_by(UsageLog.event_type)
        )
        counts = {row[0]: row[1] for row in counts_result.all()}

        # Active cases
        cases_result = await db.execute(
            select(func.count(Case.id)).where(
                and_(Case.user_id == user_id, Case.status == "active")
            )
        )
        active_cases = cases_result.scalar() or 0

        # Estimated cost (gpt-4o-mini: ~$0.15/1M input tokens)
        estimated_cost_usd = (total_tokens / 1_000_000) * 0.15

    return {
        "user_id": user_id,
        "period_days": days,
        "total_tokens": total_tokens,
        "estimated_cost_usd": round(estimated_cost_usd, 4),
        "active_cases": active_cases,
        "events": counts,
        "messages": counts.get(EventType.MESSAGE, 0),
        "emails_sent": counts.get(EventType.EMAIL_SENT, 0),
        "voice_notes": counts.get(EventType.VOICE_NOTE, 0),
        "pdfs": counts.get(EventType.PDF, 0),
        "cases_created": counts.get(EventType.CASE_CREATED, 0),
    }


async def get_all_users_summary(days: int = 30) -> list[dict]:
    """Return a summary of all users — for your admin view."""
    since = datetime.utcnow() - timedelta(days=days)

    async with AsyncSessionLocal() as db:
        users_result = await db.execute(select(User))
        users = users_result.scalars().all()

        summaries = []
        for user in users:
            token_result = await db.execute(
                select(func.sum(UsageLog.tokens_used)).where(
                    and_(
                        UsageLog.user_id == user.id,
                        UsageLog.created_at >= since,
                    )
                )
            )
            total_tokens = token_result.scalar() or 0

            msg_result = await db.execute(
                select(func.count(UsageLog.id)).where(
                    and_(
                        UsageLog.user_id == user.id,
                        UsageLog.event_type == EventType.MESSAGE,
                        UsageLog.created_at >= since,
                    )
                )
            )
            messages = msg_result.scalar() or 0

            last_active_result = await db.execute(
                select(func.max(UsageLog.created_at)).where(
                    UsageLog.user_id == user.id
                )
            )
            last_active = last_active_result.scalar()

            summaries.append({
                "telegram_id": user.telegram_id,
                "name": user.full_name or "Unknown",
                "messages_30d": messages,
                "tokens_30d": total_tokens,
                "cost_usd": round((total_tokens / 1_000_000) * 0.15, 4),
                "last_active": last_active.strftime("%d %b %Y %H:%M") if last_active else "Never",
                "gmail_connected": bool(user.gmail_access_token),
            })

        # Sort by most active
        summaries.sort(key=lambda x: x["tokens_30d"], reverse=True)
        return summaries


async def format_stats_message(user_id: int) -> str:
    """Format usage stats as a Telegram-ready message."""
    stats = await get_user_stats(user_id, days=30)

    cost = stats["estimated_cost_usd"]
    lines = [
        "📊 *Your Usage (Last 30 Days)*\n",
        f"💬 Messages: {stats['messages']}",
        f"📁 Active cases: {stats['active_cases']}",
        f"📧 Emails sent: {stats['emails_sent']}",
        f"🎙 Voice notes: {stats['voice_notes']}",
        f"📄 PDFs processed: {stats['pdfs']}",
        f"⚡ API tokens used: {stats['total_tokens']:,}",
        f"💰 Est. API cost: ${cost:.4f}",
    ]
    return "\n".join(lines)
