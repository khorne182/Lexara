# Lexara — Legal Practice Assistant

A conversational AI assistant for Nigerian lawyers, built on Telegram.

## What It Does

- **Case memory** — Tell it about your cases, it remembers everything
- **Reminders** — Court dates, filing deadlines, motions — proactive Telegram alerts
- **Court debrief** — Talk to it after court, it stores the update and offers to email your client
- **Client emails** — Drafts professional emails, sends them via your own Gmail after you confirm
- **Voice notes** — Send a voice note, it transcribes and saves it to the right case
- **Documents** — Upload a file, it summarizes and stores it against a case

## Setup

### 1. Clone and install

```bash
git clone <repo>
cd lexara
uv sync
```

### 2. Configure environment

```bash
cp .env.example .env
# Edit .env with your keys
```

### 3. Get your credentials

**Telegram Bot Token**
- Open [@BotFather](https://t.me/botfather) on Telegram
- `/newbot` → follow prompts → copy the token

**OpenAI API Key**
- https://platform.openai.com/api-keys

**Google OAuth (Gmail)**
- Go to https://console.cloud.google.com
- Create a project → Enable Gmail API
- Create OAuth 2.0 credentials (Web Application)
- Add redirect URI: `http://localhost:8000/auth/gmail/callback`
- Copy Client ID and Client Secret

### 4. Run

```bash
uv run python main.py
```

### 5. Connect Gmail

In your Telegram bot: `/connect_gmail`
Click the link, authorize with your Google account. Done.

## Deployment (Hetzner VPS)

```bash
# On your VPS
git clone <repo> && cd lexara
uv sync
cp .env.example .env && nano .env

# Update GOOGLE_REDIRECT_URI to your domain:
# GOOGLE_REDIRECT_URI=https://yourdomain.com/auth/gmail/callback

uv run python main.py
```

Use `screen` or `systemd` to keep it running.

## Commands

| Command | Description |
|---|---|
| `/start` | Onboarding |
| `/cases` | List active cases |
| `/upcoming` | Upcoming reminders |
| `/connect_gmail` | Link Gmail account |
| `/help` | Command reference |

## Just Talk To It

> "Adeyemi v GTBank was adjourned to June 3 for further affidavit"

> "What happened in the Fashola matter?"

> "Draft an email to my client about today's result"

> "I need to file a motion in the Okonkwo case by Friday"
