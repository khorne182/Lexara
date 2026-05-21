"""
Onboarding flow for new lawyers.
Steps:
  1. /start → welcome + ask for full name
  2. Name received → ask for their email address
  3. Email received → show Connect Google button + explain what it does
  4. Google connected (callback from api.py) → ask about first case
  5. First case entered → mark onboarded, hand off to main bot
"""

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ContextTypes,
    ConversationHandler,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    filters,
)
from app.models.db import AsyncSessionLocal
from app.models.database import User
from app.services.gmail import get_auth_url
from sqlalchemy import select
import re
import logging

logger = logging.getLogger(__name__)

# Conversation states
ASK_NAME = 1
ASK_EMAIL = 2
ASK_GOOGLE = 3
DONE = 4


# ─────────────────────────────────────────────────────────────────
# Step 0 — /start
# ─────────────────────────────────────────────────────────────────

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    telegram_id = str(update.effective_user.id)
    telegram_name = update.effective_user.full_name

    async with AsyncSessionLocal() as db:
        result = await db.execute(select(User).where(User.telegram_id == telegram_id))
        user = result.scalars().first()

    # Already onboarded — hand off to normal flow
    if user and user.onboarded:
        await update.message.reply_text(
            f"👋 Welcome back, *{user.full_name}*!\n\n"
            "Just talk to me naturally, or use /help to see what I can do.",
            parse_mode="Markdown",
        )
        return ConversationHandler.END

    # New user — create record and start onboarding
    async with AsyncSessionLocal() as db:
        if not user:
            user = User(telegram_id=telegram_id, full_name=telegram_name)
            db.add(user)
            await db.commit()

    await update.message.reply_text(
        "👋 Welcome to *Lexara* — your AI-powered legal practice assistant.\n\n"
        "I help Nigerian lawyers:\n"
        "⚖️ Track cases and court dates\n"
        "📅 Get smart reminders for deadlines\n"
        "📧 Send client updates without opening Gmail\n"
        "🎙 Store voice notes and documents by case\n\n"
        "Let's get you set up. It takes less than 2 minutes.\n\n"
        "*What is your full name?*",
        parse_mode="Markdown",
    )
    return ASK_NAME


# ─────────────────────────────────────────────────────────────────
# Step 1 — Receive name
# ─────────────────────────────────────────────────────────────────

async def received_name(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    telegram_id = str(update.effective_user.id)
    name = update.message.text.strip()

    if len(name) < 2:
        await update.message.reply_text("Please enter your full name.")
        return ASK_NAME

    # Save name
    async with AsyncSessionLocal() as db:
        result = await db.execute(select(User).where(User.telegram_id == telegram_id))
        user = result.scalars().first()
        if user:
            user.full_name = name
            await db.commit()

    context.user_data["name"] = name

    await update.message.reply_text(
        f"Good to meet you, *{name}*. 🤝\n\n"
        "What is your work gmail address?\n"
        "_This is how I'll identify your account._",
        parse_mode="Markdown",
    )
    return ASK_EMAIL


# ─────────────────────────────────────────────────────────────────
# Step 2 — Receive email
# ─────────────────────────────────────────────────────────────────

async def received_email(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    telegram_id = str(update.effective_user.id)
    email = update.message.text.strip().lower()

    if not re.match(r"[^@]+@[^@]+\.[^@]+", email):
        await update.message.reply_text(
            "That doesn't look like a valid email. Please enter your work email address."
        )
        return ASK_EMAIL

    # Save email
    async with AsyncSessionLocal() as db:
        result = await db.execute(select(User).where(User.telegram_id == telegram_id))
        user = result.scalars().first()
        if user:
            user.email = email
            await db.commit()

    context.user_data["email"] = email
    name = context.user_data.get("name", "Counsel")

    # Generate Google auth URL
    auth_url = await get_auth_url(telegram_id=telegram_id)
    keyboard = [[InlineKeyboardButton("🔗 Connect Google Account", url=auth_url)]]

    await update.message.reply_text(
        f"Perfect. Now let's connect your Google account.\n\n"
        f"This gives Lexara permission to:\n"
        f"📧 *Send emails* to your clients via your Gmail\n"
        f"📅 *Add court dates* to your Google Calendar\n\n"
        f"_Your emails are sent from your own Gmail — I never store their contents._\n\n"
        f"Tap the button below, then return here once connected.",
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="Markdown",
    )

    await update.message.reply_text(
        "Once you've connected your Google account, tap *Done* below.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ I've Connected Google", callback_data="onboard_google_done")],
            [InlineKeyboardButton("⏭ Skip for now", callback_data="onboard_google_skip")],
        ]),
        parse_mode="Markdown",
    )
    return ASK_GOOGLE


# ─────────────────────────────────────────────────────────────────
# Step 3 — Google connected (or skipped)
# ─────────────────────────────────────────────────────────────────

async def google_done(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    telegram_id = str(update.effective_user.id)
    skipped = query.data == "onboard_google_skip"

    # Check if actually connected
    async with AsyncSessionLocal() as db:
        result = await db.execute(select(User).where(User.telegram_id == telegram_id))
        user = result.scalars().first()
        gmail_connected = bool(user and user.gmail_access_token)

    if not skipped and not gmail_connected:
        auth_url = await get_auth_url(telegram_id=telegram_id)
        keyboard = [
            [InlineKeyboardButton("🔗 Try Again", url=auth_url)],
            [InlineKeyboardButton("⏭ Skip for now", callback_data="onboard_google_skip")],
        ]
        await query.edit_message_text(
            "I don't see a Google connection yet. Please tap the link again and complete the authorization.",
            reply_markup=InlineKeyboardMarkup(keyboard),
        )
        return ASK_GOOGLE

    # Mark onboarded
    async with AsyncSessionLocal() as db:
        result = await db.execute(select(User).where(User.telegram_id == telegram_id))
        user = result.scalars().first()
        if user:
            user.onboarded = True
            await db.commit()

    name = context.user_data.get("name", "Counsel")
    google_status = "✅ Google account connected." if gmail_connected else "⚠️ Google not connected — use /connect\\_google later."

    await query.edit_message_text(
        f"*You're all set, {name}!* 🎉\n\n"
        f"{google_status}\n\n"
        f"Here's how to get started:\n"
        f"• Tell me about a case: _'I have a new matter, Adeyemi v GTBank...'_\n"
        f"• Check your schedule: /upcoming\n"
        f"• See your cases: /cases\n\n"
        f"What case would you like to add first?",
        parse_mode="Markdown",
    )
    return ConversationHandler.END


# ─────────────────────────────────────────────────────────────────
# Fallback — /cancel during onboarding
# ─────────────────────────────────────────────────────────────────

async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.message.reply_text(
        "Onboarding cancelled. Use /start whenever you're ready."
    )
    return ConversationHandler.END


# ─────────────────────────────────────────────────────────────────
# Build the ConversationHandler
# ─────────────────────────────────────────────────────────────────

def build_onboarding_handler() -> ConversationHandler:
    return ConversationHandler(
        entry_points=[CommandHandler("start", start)],
        states={
            ASK_NAME: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, received_name),
            ],
            ASK_EMAIL: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, received_email),
            ],
            ASK_GOOGLE: [
                CallbackQueryHandler(google_done, pattern="^onboard_google_"),
            ],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
        allow_reentry=True,
        # Let other handlers work outside of onboarding
        per_message=False,
    )
