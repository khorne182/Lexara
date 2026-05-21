import os
import base64
import hashlib
import secrets
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from app.models.db import AsyncSessionLocal
from app.models.database import User
from sqlalchemy import select
import logging

logger = logging.getLogger(__name__)

SCOPES = [
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/calendar.events",
]


def _get_client_config() -> dict:
    return {
        "web": {
            "client_id": os.environ["GOOGLE_CLIENT_ID"],
            "client_secret": os.environ["GOOGLE_CLIENT_SECRET"],
            "redirect_uris": [os.getenv("GOOGLE_REDIRECT_URI", "http://localhost:8000/auth/gmail/callback")],
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
        }
    }


def _make_flow() -> Flow:
    return Flow.from_client_config(
        _get_client_config(),
        scopes=SCOPES,
        redirect_uri=os.getenv("GOOGLE_REDIRECT_URI", "http://localhost:8000/auth/gmail/callback"),
    )


def _generate_verifier() -> str:
    return secrets.token_urlsafe(64)


def _generate_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def get_auth_url(telegram_id: str) -> str:
    """
    Generate OAuth URL. Encode telegram_id AND verifier into state
    so the callback can retrieve both without any server-side storage.
    state format: "{telegram_id}:{verifier}"
    """
    verifier = _generate_verifier()
    challenge = _generate_challenge(verifier)
    state = f"{telegram_id}:{verifier}"
    logger.info(f"Generated auth state - length: {len(state)}, has colon: {':' in state}, preview: {state[:30]}...")

    flow = _make_flow()
    auth_url, _ = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="consent",
        state=state,
        code_challenge=challenge,
        code_challenge_method="S256",
    )
    return auth_url


async def exchange_code(state: str, code: str) -> tuple[str, Credentials]:
    """
    Exchange auth code for credentials.
    Parses telegram_id and verifier from state.
    Returns (telegram_id, credentials).
    """
    if ":" not in state:
        raise ValueError("Invalid state parameter. Please try /connect_google again.")

    # Split on first colon only — verifier may contain special chars
    telegram_id, verifier = state.split(":", 1)

    flow = _make_flow()
    flow.fetch_token(code=code, code_verifier=verifier)
    return telegram_id, flow.credentials


async def save_tokens(telegram_id: str, credentials: Credentials):
    async with AsyncSessionLocal() as db:
        result = await db.execute(select(User).where(User.telegram_id == telegram_id))
        user = result.scalars().first()
        if user:
            user.gmail_access_token = credentials.token
            user.gmail_refresh_token = credentials.refresh_token
            user.gmail_token_expiry = credentials.expiry
            await db.commit()


async def get_credentials(telegram_id: str) -> Credentials | None:
    async with AsyncSessionLocal() as db:
        result = await db.execute(select(User).where(User.telegram_id == telegram_id))
        user = result.scalars().first()
        if not user or not user.gmail_access_token:
            return None

        creds = Credentials(
            token=user.gmail_access_token,
            refresh_token=user.gmail_refresh_token,
            token_uri="https://oauth2.googleapis.com/token",
            client_id=os.getenv("GOOGLE_CLIENT_ID"),
            client_secret=os.getenv("GOOGLE_CLIENT_SECRET"),
            scopes=SCOPES,
        )

        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            user.gmail_access_token = creds.token
            user.gmail_token_expiry = creds.expiry
            await db.commit()

        return creds


async def send_email(telegram_id: str, to: str, subject: str, body: str) -> bool:
    creds = await get_credentials(telegram_id)
    if not creds:
        return False
    try:
        service = build("gmail", "v1", credentials=creds)
        message = MIMEMultipart("alternative")
        message["To"] = to
        message["Subject"] = subject
        message.attach(MIMEText(body, "plain"))
        raw = base64.urlsafe_b64encode(message.as_bytes()).decode()
        service.users().messages().send(userId="me", body={"raw": raw}).execute()
        return True
    except Exception as e:
        logger.error(f"Gmail send error: {e}")
        return False


def is_gmail_connected(user: User) -> bool:
    return bool(user.gmail_access_token and user.gmail_refresh_token)
