from sqlalchemy import (
    Column, Integer, String, Text, DateTime, Boolean, ForeignKey, Enum
)
from sqlalchemy.orm import DeclarativeBase, relationship
from datetime import datetime
import enum


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True)
    telegram_id = Column(String, unique=True, nullable=False, index=True)
    full_name = Column(String)
    email = Column(String)                        # lawyer's own email
    gmail_access_token = Column(Text)
    gmail_refresh_token = Column(Text)
    gmail_token_expiry = Column(DateTime)
    oauth_code_verifier = Column(String, nullable=True)
    onboarded = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    cases = relationship("Case", back_populates="user", cascade="all, delete")
    reminders = relationship("Reminder", back_populates="user", cascade="all, delete")


class CaseStatus(str, enum.Enum):
    ACTIVE = "active"
    CONCLUDED = "concluded"
    ADJOURNED = "adjourned"
    STAYED = "stayed"


class Case(Base):
    __tablename__ = "cases"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    title = Column(String, nullable=False)          # e.g. "Adeyemi v. GTBank"
    case_number = Column(String)                    # e.g. "SUIT/OY/123/2024"
    court = Column(String)                          # e.g. "Oyo State High Court"
    client_name = Column(String)
    client_email = Column(String)
    status = Column(Enum(CaseStatus), default=CaseStatus.ACTIVE)
    next_date = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    user = relationship("User", back_populates="cases")
    memories = relationship("CaseMemory", back_populates="case", cascade="all, delete")
    reminders = relationship("Reminder", back_populates="case", cascade="all, delete")


class MemoryType(str, enum.Enum):
    DEBRIEF = "debrief"         # post-court discussion
    VOICE_NOTE = "voice_note"   # transcribed voice note
    FILE = "file"               # uploaded document summary
    MANUAL = "manual"           # lawyer typed it directly
    SYSTEM = "system"           # auto-generated (e.g. email sent log)


class CaseMemory(Base):
    __tablename__ = "case_memories"

    id = Column(Integer, primary_key=True)
    case_id = Column(Integer, ForeignKey("cases.id"), nullable=False)
    memory_type = Column(Enum(MemoryType), default=MemoryType.MANUAL)
    content = Column(Text, nullable=False)          # the actual memory text
    source_file = Column(String, nullable=True)     # original filename if uploaded
    created_at = Column(DateTime, default=datetime.utcnow)

    case = relationship("Case", back_populates="memories")


class ReminderType(str, enum.Enum):
    COURT_DATE = "court_date"
    MOTION_DEADLINE = "motion_deadline"
    FILING_DEADLINE = "filing_deadline"
    CUSTOM = "custom"


class Reminder(Base):
    __tablename__ = "reminders"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    case_id = Column(Integer, ForeignKey("cases.id"), nullable=True)
    reminder_type = Column(Enum(ReminderType), default=ReminderType.CUSTOM)
    title = Column(String, nullable=False)
    due_date = Column(DateTime, nullable=False)
    notes = Column(Text, nullable=True)
    sent_7d = Column(Boolean, default=False)
    sent_3d = Column(Boolean, default=False)
    sent_1d = Column(Boolean, default=False)
    sent_morning = Column(Boolean, default=False)
    is_done = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    user = relationship("User", back_populates="reminders")
    case = relationship("Case", back_populates="reminders")


class PendingEmail(Base):
    __tablename__ = "pending_emails"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    case_id = Column(Integer, ForeignKey("cases.id"), nullable=True)
    to_email = Column(String, nullable=False)
    subject = Column(String, nullable=False)
    body = Column(Text, nullable=False)
    confirmed = Column(Boolean, default=False)
    sent = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class EventType(str, enum.Enum):
    MESSAGE = "message"               # lawyer sent a text message
    VOICE_NOTE = "voice_note"         # voice note transcribed
    DOCUMENT = "document"             # document uploaded
    PDF = "pdf"                       # PDF uploaded and parsed
    EMAIL_SENT = "email_sent"         # client email sent via Gmail
    EMAIL_DRAFTED = "email_drafted"   # email drafted but not yet sent
    CASE_CREATED = "case_created"     # new case created
    CASE_UPDATED = "case_updated"     # case details updated
    CASE_CLOSED = "case_closed"       # case marked concluded
    REMINDER_SENT = "reminder_sent"   # reminder fired to user
    CALENDAR_EVENT = "calendar_event" # event pushed to Google Calendar


class UsageLog(Base):
    __tablename__ = "usage_logs"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    event_type = Column(Enum(EventType), nullable=False)
    tokens_used = Column(Integer, default=0)       # OpenAI tokens consumed
    model = Column(String, nullable=True)          # gpt-4o-mini, whisper-1, etc.
    case_id = Column(Integer, ForeignKey("cases.id"), nullable=True)
    meta = Column(Text, nullable=True)             # JSON string for extra context
    created_at = Column(DateTime, default=datetime.utcnow)
