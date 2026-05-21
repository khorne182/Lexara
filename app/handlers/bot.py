from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ContextTypes, CommandHandler, MessageHandler,
    CallbackQueryHandler, filters, ConversationHandler,
)
from app.models.db import AsyncSessionLocal
from app.models.database import User, Case, CaseMemory, PendingEmail, MemoryType
from app.services.ai import chat, transcribe_audio, summarize_document
from app.services.actions import extract_actions, execute_actions, store_memory
from app.services.gmail import get_auth_url, send_email, is_gmail_connected
from app.services.metrics import log_event, format_stats_message
from app.services.pdf import extract_pdf_text
from app.models.database import EventType
from app.handlers.onboarding import build_onboarding_handler
from sqlalchemy import select
import os
import logging
import tempfile
import aiofiles
import aiohttp

logger = logging.getLogger(__name__)

# Conversation states
AWAITING_EMAIL_CONFIRM = "AWAITING_EMAIL_CONFIRM"

# In-memory conversation histories per telegram_id
# { telegram_id: [{"role": ..., "content": ...}] }
conversation_histories: dict[str, list] = {}

# Pending email confirmations { telegram_id: pending_email_id }
pending_confirmations: dict[str, int] = {}


# ─────────────────────────── helpers ────────────────────────────

async def get_or_create_user(telegram_id: str, full_name: str) -> User:
    async with AsyncSessionLocal() as db:
        result = await db.execute(select(User).where(User.telegram_id == telegram_id))
        user = result.scalars().first()
        if not user:
            user = User(telegram_id=telegram_id, full_name=full_name)
            db.add(user)
            await db.commit()
            await db.refresh(user)
        return user


async def find_case_by_mention(user_id: int, text: str) -> Case | None:
    """Try to find which case the user is talking about from their message."""
    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(Case).where(Case.user_id == user_id, Case.status == "active")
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


def split_message(text: str, limit: int = 4000) -> list[str]:
    """Split long messages for Telegram's 4096 char limit."""
    if len(text) <= limit:
        return [text]
    parts = []
    while text:
        parts.append(text[:limit])
        text = text[limit:]
    return parts


# ─────────────────────────── commands ────────────────────────────


# start handler moved to app/handlers/onboarding.py


async def connect_gmail(update: Update, context: ContextTypes.DEFAULT_TYPE):
    telegram_id = str(update.effective_user.id)
    auth_url = await get_auth_url(telegram_id=telegram_id)
    keyboard = [[InlineKeyboardButton("🔗 Connect Gmail", url=auth_url)]]
    await update.message.reply_text(
        "Click below to connect your Gmail account.\nI'll only use it to *send* emails — I won't read your inbox.",
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="Markdown",
    )


async def list_cases(update: Update, context: ContextTypes.DEFAULT_TYPE):
    telegram_id = str(update.effective_user.id)
    async with AsyncSessionLocal() as db:
        user_result = await db.execute(select(User).where(User.telegram_id == telegram_id))
        user = user_result.scalars().first()
        if not user:
            await update.message.reply_text("Please use /start first.")
            return

        result = await db.execute(
            select(Case).where(Case.user_id == user.id, Case.status == "active")
        )
        cases = result.scalars().all()

    if not cases:
        await update.message.reply_text("You have no active cases. Tell me about one and I'll create it.")
        return

    lines = ["📁 *Active Cases:*\n"]
    for c in cases:
        next_date = c.next_date.strftime("%d %b %Y") if c.next_date else "No date set"
        lines.append(f"*{c.title}*")
        lines.append(f"  Case No: {c.case_number or '—'}")
        lines.append(f"  Court: {c.court or '—'}")
        lines.append(f"  Client: {c.client_name or '—'}")
        lines.append(f"  Next Date: {next_date}\n")

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def upcoming_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Show upcoming reminders."""
    from app.models.database import Reminder
    from datetime import timedelta
    from datetime import datetime

    telegram_id = str(update.effective_user.id)
    now = datetime.utcnow()

    async with AsyncSessionLocal() as db:
        user_result = await db.execute(select(User).where(User.telegram_id == telegram_id))
        user = user_result.scalars().first()
        if not user:
            return

        result = await db.execute(
            select(Reminder)
            .where(
                Reminder.user_id == user.id,
                Reminder.is_done == False,
                Reminder.due_date >= now,
            )
            .order_by(Reminder.due_date)
            .limit(10)
        )
        reminders = result.scalars().all()

    if not reminders:
        await update.message.reply_text("✅ No upcoming reminders.")
        return

    lines = ["📅 *Upcoming:*\n"]
    for r in reminders:
        days = (r.due_date - now).days
        label = "Today" if days == 0 else f"in {days} day{'s' if days != 1 else ''}"
        lines.append(f"• *{r.title}* — {r.due_date.strftime('%d %b %Y')} ({label})")

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (
        "*Lexara — Commands*\n\n"
        "/start — Welcome & intro\n"
        "/cases — List your active cases\n"
        "/upcoming — Show upcoming reminders\n"
        "/connect\\_gmail — Link your Gmail account\n"
        "/help — This message\n\n"
        "*Just talk to me naturally:*\n"
        "• _'Adeyemi v GTBank was adjourned to June 3'_\n"
        "• _'What happened in the Fashola matter?'_\n"
        "• _'Draft a client email for today's adjournment'_\n"
        "• Send a voice note or document about a case\n"
    )
    await update.message.reply_text(text, parse_mode="Markdown")


# ─────────────────────────── message handler ────────────────────────────

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    telegram_id = str(update.effective_user.id)
    user_text = update.message.text

    user = await get_or_create_user(telegram_id, update.effective_user.full_name)
    history = conversation_histories.get(telegram_id, [])

    # Check if user is in email confirmation flow
    if telegram_id in pending_confirmations:
        await handle_email_confirmation(update, context, user, user_text)
        return

    await update.message.chat.send_action("typing")

    reply, updated_history, tokens = await chat(user.id, user_text, history)
    await log_event(user.id, EventType.MESSAGE, tokens_used=tokens, model="gpt-4o-mini")
    conversation_histories[telegram_id] = updated_history

    # Parse and execute any actions embedded in reply
    clean_reply, actions = extract_actions(reply)
    confirmations = await execute_actions(user.id, actions, telegram_id=telegram_id)

    # Store as case memory if it looks like a debrief
    debrief_keywords = ["adjourned", "judgment", "ruling", "hearing", "court", "filed", "motion", "settled"]
    if any(kw in user_text.lower() for kw in debrief_keywords):
        case = await find_case_by_mention(user.id, user_text)
        if case:
            await store_memory(case.id, user_text, MemoryType.DEBRIEF)

    # Handle draft_email action specially
    for action in actions:
        if action.get("action") == "draft_email":
            await present_email_draft(update, context, user, action)
            clean_reply = clean_reply.replace("draft_email", "").strip()
            return

    # Send reply
    final_text = clean_reply
    if confirmations:
        final_text += "\n\n" + "\n".join(confirmations)

    for part in split_message(final_text):
        await update.message.reply_text(part, parse_mode="Markdown")


async def present_email_draft(update, context, user: User, action: dict):
    """Show drafted email with confirm/edit options."""
    subject = action.get("subject", "Case Update")
    body = action.get("body", "")

    async with AsyncSessionLocal() as db:
        pending = PendingEmail(
            user_id=user.id,
            to_email="",  # will be filled on confirm
            subject=subject,
            body=body,
        )
        db.add(pending)
        await db.commit()
        await db.refresh(pending)

    pending_confirmations[str(user.telegram_id)] = pending.id

    text = (
        f"📧 *Draft Email Ready*\n\n"
        f"*Subject:* {subject}\n\n"
        f"{body}\n\n"
        f"---\n"
        f"Reply with the client's email address to send, or type *cancel* to discard."
    )
    await update.message.reply_text(text, parse_mode="Markdown")


async def handle_email_confirmation(update, context, user: User, user_text: str):
    telegram_id = str(user.telegram_id)

    if user_text.lower().strip() == "cancel":
        del pending_confirmations[telegram_id]
        await update.message.reply_text("❌ Email discarded.")
        return

    # Expect an email address
    import re
    email_pattern = r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}"
    match = re.search(email_pattern, user_text)

    if not match:
        await update.message.reply_text(
            "I need a valid email address to send to. Please provide it, or type *cancel*.",
            parse_mode="Markdown",
        )
        return

    to_email = match.group(0)
    pending_id = pending_confirmations[telegram_id]

    async with AsyncSessionLocal() as db:
        result = await db.execute(select(PendingEmail).where(PendingEmail.id == pending_id))
        pending = result.scalars().first()

        if not pending:
            del pending_confirmations[telegram_id]
            return

        pending.to_email = to_email

        # Check Gmail is connected
        user_result = await db.execute(select(User).where(User.telegram_id == telegram_id))
        db_user = user_result.scalars().first()

        if not is_gmail_connected(db_user):
            await update.message.reply_text(
                "⚠️ Your Gmail is not connected. Use /connect\\_gmail first.",
                parse_mode="Markdown",
            )
            del pending_confirmations[telegram_id]
            return

        await db.commit()

    # Show final confirm with inline buttons
    keyboard = [
        [
            InlineKeyboardButton("✅ Send", callback_data=f"send_email:{pending_id}:{to_email}"),
            InlineKeyboardButton("❌ Cancel", callback_data=f"cancel_email:{pending_id}"),
        ]
    ]
    await update.message.reply_text(
        f"Send this email to *{to_email}*?",
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="Markdown",
    )
    del pending_confirmations[telegram_id]


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    telegram_id = str(update.effective_user.id)
    data = query.data

    if data.startswith("send_email:"):
        _, pending_id, to_email = data.split(":", 2)
        async with AsyncSessionLocal() as db:
            result = await db.execute(select(PendingEmail).where(PendingEmail.id == int(pending_id)))
            pending = result.scalars().first()
            if not pending:
                await query.edit_message_text("Email not found.")
                return

            success = await send_email(telegram_id, to_email, pending.subject, pending.body)
            if success:
                pending.sent = True
                pending.confirmed = True
                await db.commit()
                await query.edit_message_text(f"✅ Email sent to {to_email}.")
            else:
                await query.edit_message_text("❌ Failed to send email. Check your Gmail connection with /connect_gmail.")

    elif data.startswith("cancel_email:"):
        await query.edit_message_text("❌ Email cancelled.")


# ─────────────────────────── voice notes ────────────────────────────

async def handle_voice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    telegram_id = str(update.effective_user.id)
    user = await get_or_create_user(telegram_id, update.effective_user.full_name)

    await update.message.reply_text("🎙 Transcribing your voice note...")

    voice = update.message.voice
    file = await context.bot.get_file(voice.file_id)

    with tempfile.NamedTemporaryFile(suffix=".ogg", delete=False) as tmp:
        tmp_path = tmp.name

    await file.download_to_drive(tmp_path)

    transcript = await transcribe_audio(tmp_path)
    os.unlink(tmp_path)

    await update.message.reply_text(f"📝 *Transcription:*\n{transcript}", parse_mode="Markdown")

    # Now process it as a message
    history = conversation_histories.get(telegram_id, [])
    reply, updated_history, tokens = await chat(user.id, f"[Voice note transcription]: {transcript}", history)
    await log_event(user.id, EventType.VOICE_NOTE, tokens_used=tokens, model="gpt-4o-mini")
    conversation_histories[telegram_id] = updated_history

    clean_reply, actions = extract_actions(reply)
    confirmations = await execute_actions(user.id, actions, telegram_id=telegram_id)

    # Store as voice memory
    case = await find_case_by_mention(user.id, transcript)
    if case:
        await store_memory(case.id, f"[Voice note]: {transcript}", MemoryType.VOICE_NOTE)
        confirmations.append(f"🎙 Voice note saved to *{case.title}*.")

    final = clean_reply
    if confirmations:
        final += "\n\n" + "\n".join(confirmations)

    for part in split_message(final):
        await update.message.reply_text(part, parse_mode="Markdown")


# ─────────────────────────── document uploads ────────────────────────────

async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    telegram_id = str(update.effective_user.id)
    user = await get_or_create_user(telegram_id, update.effective_user.full_name)

    doc = update.message.document
    filename = doc.file_name or "document"
    ext = os.path.splitext(filename)[1].lower()
    is_pdf = ext == ".pdf"

    await update.message.reply_text(
        f"📄 Processing *{filename}*..." + (" Reading PDF..." if is_pdf else ""),
        parse_mode="Markdown"
    )

    file = await context.bot.get_file(doc.file_id)

    with tempfile.NamedTemporaryFile(delete=False, suffix=ext) as tmp:
        tmp_path = tmp.name
    await file.download_to_drive(tmp_path)

    text_content = ""
    page_count = 0

    if is_pdf:
        text_content, page_count = await extract_pdf_text(tmp_path)
        if not text_content.strip():
            os.unlink(tmp_path)
            await update.message.reply_text(
                "⚠️ I couldn't extract text from this PDF. "
                "It may be a scanned image. Try sending it as a photo or paste the relevant text."
            )
            return
    else:
        try:
            async with aiofiles.open(tmp_path, "r", encoding="utf-8", errors="ignore") as f:
                text_content = await f.read()
        except Exception:
            text_content = ""

    os.unlink(tmp_path)

    if not text_content.strip():
        await update.message.reply_text(
            "I couldn't extract text from this file. Try a PDF or .txt format."
        )
        return

    # Find associated case from caption or filename
    case = await find_case_by_mention(user.id, update.message.caption or filename)

    summary_target = case.title if case else "General"
    summary = await summarize_document(text_content, summary_target)

    event_type = EventType.PDF if is_pdf else EventType.DOCUMENT
    page_info = f" ({page_count} pages)" if is_pdf and page_count else ""

    reply_text = f"📋 *Summary of {filename}{page_info}:*\n\n{summary}"

    if case:
        await store_memory(case.id, f"[{'PDF' if is_pdf else 'Document'}: {filename}]\n{summary}", MemoryType.FILE)
        await log_event(user.id, event_type, case_id=case.id, meta={"filename": filename, "pages": page_count})
        reply_text += f"\n\n✅ Saved to case: *{case.title}*"
    else:
        await log_event(user.id, event_type, meta={"filename": filename, "pages": page_count})
        reply_text += "\n\n💡 _Add the case name in the caption to link this document to a case._"

    for part in split_message(reply_text):
        await update.message.reply_text(part, parse_mode="Markdown")


# ─────────────────────────── register handlers ────────────────────────────

def register_handlers(app):
    # Onboarding flow — must be registered first, handles /start
    app.add_handler(build_onboarding_handler())

    # Regular commands
    app.add_handler(CommandHandler("connect_google", connect_google))
    app.add_handler(CommandHandler("calendar", calendar_cmd))
    app.add_handler(CommandHandler("connect_gmail", connect_gmail))
    app.add_handler(CommandHandler("cases", list_cases))
    app.add_handler(CommandHandler("upcoming", upcoming_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("closed", closed_cases_cmd))
    app.add_handler(CommandHandler("stats", stats_cmd))
    app.add_handler(CommandHandler("admin", admin_cmd))
    app.add_handler(CommandHandler("kb", kb_cmd))

    # Message handlers
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    app.add_handler(MessageHandler(filters.VOICE, handle_voice))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document))
    app.add_handler(CallbackQueryHandler(handle_callback))


async def connect_google(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Single OAuth flow for both Gmail and Google Calendar."""
    telegram_id = str(update.effective_user.id)
    auth_url = await get_auth_url(telegram_id=telegram_id)
    keyboard = [[InlineKeyboardButton("🔗 Connect Google Account", url=auth_url)]]
    await update.message.reply_text(
        "Tap below to connect your Google account.\n\n"
        "This gives Lexara permission to:\n"
        "• 📧 Send emails via your Gmail\n"
        "• 📅 Add court dates to your Google Calendar\n\n"
        "_You will only need to do this once._",
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="Markdown",
    )


async def calendar_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Show upcoming Google Calendar events for the next 7 days."""
    from app.services.calendar import get_upcoming_events

    telegram_id = str(update.effective_user.id)
    await update.message.chat.send_action("typing")

    events = await get_upcoming_events(telegram_id, days=7)

    if not events:
        await update.message.reply_text(
            "📅 No upcoming events in your Google Calendar for the next 7 days.\n"
            "If your account isn't connected yet, use /connect\\_google.",
            parse_mode="Markdown",
        )
        return

    lines = ["📅 *Your next 7 days (Google Calendar):*\n"]
    for e in events:
        lines.append(f"• *{e['title']}*")
        lines.append(f"  {e['start']}")
        if e.get("location"):
            lines.append(f"  📍 {e['location']}")
        lines.append("")

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def closed_cases_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """List concluded cases."""
    from app.models.database import CaseStatus
    telegram_id = str(update.effective_user.id)
    async with AsyncSessionLocal() as db:
        user_result = await db.execute(select(User).where(User.telegram_id == telegram_id))
        user = user_result.scalars().first()
        if not user:
            await update.message.reply_text("Please use /start first.")
            return

        result = await db.execute(
            select(Case).where(
                Case.user_id == user.id,
                Case.status == CaseStatus.CONCLUDED,
            ).order_by(Case.updated_at.desc()).limit(20)
        )
        cases = result.scalars().all()

    if not cases:
        await update.message.reply_text("No concluded cases yet.")
        return

    lines = ["📁 *Concluded Cases:*\n"]
    for c in cases:
        lines.append(f"• *{c.title}* — {c.case_number or 'No number'}")
    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def stats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Show usage stats for the current user."""
    telegram_id = str(update.effective_user.id)
    async with AsyncSessionLocal() as db:
        user_result = await db.execute(select(User).where(User.telegram_id == telegram_id))
        user = user_result.scalars().first()
        if not user:
            await update.message.reply_text("Please use /start first.")
            return

    await update.message.chat.send_action("typing")
    message = await format_stats_message(user.id)
    await update.message.reply_text(message, parse_mode="Markdown")


async def admin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin-only: show all users summary. Only works for your telegram ID."""
    from app.services.metrics import get_all_users_summary
    import os

    telegram_id = str(update.effective_user.id)
    admin_id = os.getenv("ADMIN_TELEGRAM_ID", "")

    if telegram_id != admin_id:
        await update.message.reply_text("⛔ Unauthorized.")
        return

    await update.message.chat.send_action("typing")
    summaries = await get_all_users_summary(days=30)

    if not summaries:
        await update.message.reply_text("No users yet.")
        return

    lines = ["👥 *All Users — Last 30 Days*\n"]
    for s in summaries:
        lines.append(
            f"*{s['name']}* (`{s['telegram_id']}`)\n"
            f"  💬 {s['messages_30d']} msgs | ⚡ {s['tokens_30d']:,} tokens | 💰 ${s['cost_usd']}\n"
            f"  📡 Last active: {s['last_active']} | Gmail: {'✅' if s['gmail_connected'] else '❌'}\n"
        )

    for part in split_message("\n".join(lines)):
        await update.message.reply_text(part, parse_mode="Markdown")


async def kb_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Show knowledge base stats — admin only."""
    from app.services.rag import get_kb_stats, ingest_all
    import os

    telegram_id = str(update.effective_user.id)
    admin_id = os.getenv("ADMIN_TELEGRAM_ID", "")

    if telegram_id != admin_id:
        await update.message.reply_text("⛔ Unauthorized.")
        return

    await update.message.chat.send_action("typing")

    # Sub-command handling
    args = context.args or []

    if args and args[0] == "refresh":
        await update.message.reply_text("🔄 Ingesting knowledge base documents...")
        result = await ingest_all()
        await update.message.reply_text(
            f"✅ *Knowledge Base Updated*\n\n"
            f"PDFs processed: {result['total_pdfs']}\n"
            f"New chunks added: {result['total_chunks']}",
            parse_mode="Markdown",
        )
        return

    stats = await get_kb_stats()

    if stats["total_chunks"] == 0:
        await update.message.reply_text(
            "📚 *Knowledge Base is empty.*\n\n"
            "Add PDF documents to the `knowledge_base/` folder on the server,\n"
            "then run `/kb refresh` to ingest them.\n\n"
            "*Suggested documents:*\n"
            "• High Court (Civil Procedure) Rules\n"
            "• Constitution of Nigeria 1999\n"
            "• Evidence Act 2011\n"
            "• Companies and Allied Matters Act\n"
            "• Criminal Procedure Code",
            parse_mode="Markdown",
        )
        return

    docs = "\n".join(f"  • {d}" for d in stats["documents"]) or "None"
    await update.message.reply_text(
        f"📚 *Knowledge Base Stats*\n\n"
        f"Total chunks: {stats['total_chunks']:,}\n"
        f"Embedding model: `{stats['embedding_model']}`\n"
        f"Chunk size: {stats['chunk_size']} chars\n\n"
        f"*Documents:*\n{docs}\n\n"
        f"Run `/kb refresh` to re-ingest after adding new PDFs.",
        parse_mode="Markdown",
    )
