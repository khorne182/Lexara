from apscheduler.schedulers.asyncio import AsyncIOScheduler
from app.models.db import AsyncSessionLocal
from app.models.database import Reminder, ReminderType, User
from sqlalchemy import select
from datetime import datetime, timedelta
import logging

logger = logging.getLogger(__name__)

scheduler = AsyncIOScheduler()
_bot = None


def set_bot(bot):
    global _bot
    _bot = bot


# Per reminder type: how many days before the deadline you need to ACT
# e.g. filing_deadline: you need 3 days lead time to actually file
ACTION_LEAD_DAYS = {
    ReminderType.FILING_DEADLINE: 3,
    ReminderType.MOTION_DEADLINE: 2,
    ReminderType.COURT_DATE: 0,
    ReminderType.CUSTOM: 0,
}

# What action hint to append on the day you need to act
ACTION_HINTS = {
    ReminderType.FILING_DEADLINE: "📋 *You need to file today* to meet this deadline with processing time.",
    ReminderType.MOTION_DEADLINE: "📋 *File your motion today* — deadline is approaching.",
    ReminderType.COURT_DATE: "⚖️ Confirm attendance and prepare your brief.",
    ReminderType.CUSTOM: "",
}


def _build_reminder_message(reminder: Reminder, days_until: int) -> str | None:
    """
    Build the reminder message for a given reminder and days remaining.
    Returns None if no message should be sent right now.
    Accounts for lead time — e.g. filing deadlines need action 3 days before.
    """
    lead = ACTION_LEAD_DAYS.get(reminder.reminder_type, 0)
    hint = ACTION_HINTS.get(reminder.reminder_type, "")
    due_str = reminder.due_date.strftime("%d %B %Y")

    # Day-of (or overdue)
    if days_until <= 0 and not reminder.sent_morning:
        lines = [f"🚨 *TODAY* — {reminder.title}", f"📅 {due_str}"]
        if hint:
            lines.append(hint)
        return "\n".join(lines)

    # Action day alert — fires when days_until == lead (if lead > 0)
    # e.g. filing deadline in 3 days → "you need to file TODAY"
    if lead > 0 and days_until == lead and not reminder.sent_3d:
        lines = [
            f"⚠️ *Action required* — {reminder.title}",
            f"📅 Deadline: {due_str} ({days_until} days away)",
            hint,
        ]
        return "\n".join(l for l in lines if l)

    # Standard intervals
    if days_until <= 1 and not reminder.sent_1d:
        lines = [f"⏰ *TOMORROW* — {reminder.title}", f"📅 {due_str}"]
        if hint:
            lines.append(hint)
        return "\n".join(lines)

    if days_until <= 3 and not reminder.sent_3d:
        return f"📌 *{days_until} days away* — {reminder.title}\n📅 {due_str}"

    if days_until <= 7 and not reminder.sent_7d:
        return f"🗓 *Coming up in {days_until} days* — {reminder.title}\n📅 {due_str}"

    return None


async def check_and_send_reminders():
    """Run every hour. Send smart reminders with action hints."""
    if not _bot:
        return

    now = datetime.utcnow()

    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(Reminder, User)
            .join(User, Reminder.user_id == User.id)
            .where(Reminder.is_done == False, Reminder.due_date >= now)
        )
        rows = result.all()

        for reminder, user in rows:
            days_until = (reminder.due_date - now).days
            message = _build_reminder_message(reminder, days_until)

            if not message:
                continue

            # Update sent flags
            if days_until <= 0:
                reminder.sent_morning = True
                reminder.is_done = True
            elif days_until <= 1:
                reminder.sent_1d = True
            elif days_until <= 3:
                reminder.sent_3d = True
            elif days_until <= 7:
                reminder.sent_7d = True

            try:
                await _bot.send_message(
                    chat_id=user.telegram_id,
                    text=message,
                    parse_mode="Markdown",
                )
                logger.info(f"Reminder sent to {user.telegram_id}: {reminder.title}")
            except Exception as e:
                logger.error(f"Failed to send reminder to {user.telegram_id}: {e}")

        await db.commit()


async def send_daily_briefing():
    """Send a morning briefing at 7AM WAT with smart action flags."""
    if not _bot:
        return

    now = datetime.utcnow()
    week_out = now + timedelta(days=7)

    async with AsyncSessionLocal() as db:
        users_result = await db.execute(select(User).where(User.onboarded == True))
        users = users_result.scalars().all()

        for user in users:
            reminders_result = await db.execute(
                select(Reminder)
                .where(
                    Reminder.user_id == user.id,
                    Reminder.is_done == False,
                    Reminder.due_date >= now,
                    Reminder.due_date <= week_out,
                )
                .order_by(Reminder.due_date)
            )
            upcoming = reminders_result.scalars().all()

            if not upcoming:
                continue

            lines = ["☀️ *Good morning! Here's your week:*\n"]
            for r in upcoming:
                days = (r.due_date - now).days
                lead = ACTION_LEAD_DAYS.get(r.reminder_type, 0)

                if days == 0:
                    label = "🚨 *TODAY*"
                elif days == 1:
                    label = "⏰ Tomorrow"
                elif lead > 0 and days <= lead:
                    label = f"⚠️ *Act now* — due in {days} days"
                else:
                    label = f"In {days} day{'s' if days != 1 else ''}"

                lines.append(f"• {r.title} — {label} ({r.due_date.strftime('%d %b')})")

            try:
                await _bot.send_message(
                    chat_id=user.telegram_id,
                    text="\n".join(lines),
                    parse_mode="Markdown",
                )
            except Exception as e:
                logger.error(f"Daily briefing failed for {user.telegram_id}: {e}")


def start_scheduler():
    scheduler.add_job(check_and_send_reminders, "interval", hours=1, id="reminders")
    scheduler.add_job(send_daily_briefing, "cron", hour=6, minute=0, id="briefing")
    scheduler.start()
    logger.info("Scheduler started.")
