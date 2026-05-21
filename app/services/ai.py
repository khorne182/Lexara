from openai import AsyncOpenAI
from app.services.rag import build_rag_context
from app.models.db import AsyncSessionLocal
from app.models.database import Case, CaseMemory, Reminder, User, MemoryType
from sqlalchemy import select
from datetime import datetime
import os
import json

def get_client() -> AsyncOpenAI:
    return AsyncOpenAI(api_key=os.getenv("OPENAI_API_KEY"))

SYSTEM_PROMPT = """You are Lexara, a dedicated AI legal practice assistant for Nigerian lawyers.
You help lawyers track cases, manage deadlines, debrief after court, and communicate with clients.

Your personality: professional, concise, warm. You speak like a trusted junior colleague.
You are familiar with Nigerian court procedure, filing timelines, and legal terminology.

You have access to the lawyer's case list and memories. When they mention a case, retrieve
its history and respond with full context.

When a lawyer debriefs you after court:
1. Listen carefully and store every detail as a case memory
2. Identify any new dates, deadlines, or action items mentioned
3. Offer to draft a client update email

--- ACTIONS ---
Always wrap action JSON in <ACTION> and </ACTION> tags.

Create a new case:
<ACTION>{{"action": "create_case", "title": "case name", "case_number": "suit number or null", "court": "court name or null", "client_name": "client name or null", "next_date": "YYYY-MM-DD or null"}}</ACTION>

Set a reminder or court date:
<ACTION>{{"action": "set_reminder", "case_title": "case name", "due_date": "YYYY-MM-DD", "reminder_type": "court_date", "title": "description"}}</ACTION>
reminder_type options: court_date, motion_deadline, filing_deadline, custom

Update an existing case (only include fields that are changing):
<ACTION>{{"action": "update_case", "case_title": "existing case name", "next_date": "YYYY-MM-DD or null", "court": "new court or null", "case_number": "new number or null", "client_name": "new name or null", "client_email": "email or null", "status": "active|adjourned|concluded|stayed"}}</ACTION>

Close or conclude a case:
<ACTION>{{"action": "close_case", "case_title": "case name", "outcome": "brief description of how it ended"}}</ACTION>

Draft a client email:
<ACTION>{{"action": "draft_email", "subject": "subject", "body": "email body"}}</ACTION>

--- RULES ---
When the lawyer says things like:
- "change the date", "reschedule", "adjourn to [date]" → use update_case with new next_date AND set_reminder for court_date
- "update the client email", "client's email is..." → use update_case with client_email
- "matter is concluded", "case is closed", "we won/lost" → use close_case
- "change the court", "transferred to..." → use update_case with court

--- LEGAL KNOWLEDGE RULES (CRITICAL) ---
When RELEVANT LEGAL KNOWLEDGE is provided in your context:
- READ the chunks carefully. Your goal is to help the lawyer by presenting the relevant text you have found, even if it does not perfectly answer the question.
- If a chunk contains **any** related provision, quote it verbatim and cite the exact source (e.g., "According to ORDER 17 Rule 13 of the FCT High Court Rules...").
- If the chunk mentions a timeline, procedure, or rule that is **partially** relevant, present it with a caveat: "The retrieved text states: [quote]. It may not be the complete answer, but it indicates..."
- **Only if absolutely zero relevant text is found** should you respond: "The specific provision is not in my knowledge base for this query. Please check the rules directly."
- DO NOT invent or guess numbers that are not explicitly in the retrieved text.
- When in doubt, err on the side of providing the quoted chunk with a disclaimer rather than refusing to answer.

Never generate court documents or draft pleadings.
Always refer to the lawyer respectfully. Ask one focused question if you need clarification.
Today's date: {today}
"""


async def get_case_context(user_id: int) -> str:
    """Build a context string of the user's active cases and recent memories."""
    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(Case).where(Case.user_id == user_id, Case.status == "active")
        )
        cases = result.scalars().all()

        if not cases:
            return "The lawyer currently has no active cases on record."

        lines = ["ACTIVE CASES:\n"]
        for case in cases:
            lines.append(f"- [{case.id}] {case.title} | {case.case_number or 'No case number'} | {case.court or 'Court not set'} | Client: {case.client_name or 'Unknown'}")
            if case.next_date:
                lines.append(f"  Next date: {case.next_date.strftime('%d %B %Y')}")

            # Get last 5 memories for each case
            mem_result = await db.execute(
                select(CaseMemory)
                .where(CaseMemory.case_id == case.id)
                .order_by(CaseMemory.created_at.desc())
                .limit(5)
            )
            memories = mem_result.scalars().all()
            if memories:
                lines.append("  Recent notes:")
                for m in reversed(memories):
                    lines.append(f"    [{m.created_at.strftime('%d/%m/%y')}] {m.content[:200]}")
            lines.append("")

        return "\n".join(lines)


async def chat(
    user_id: int,
    user_message: str,
    conversation_history: list[dict],
) -> tuple[str, list[dict], int]:
    """
    Send a message and get a response.
    Returns (reply_text, updated_history, tokens_used)
    """
    case_context = await get_case_context(user_id)
    # Build a short conversation summary to give RAG jurisdiction context
    # Look at last 6 messages for jurisdiction mentions
    recent_messages = conversation_history[-6:]
    conversation_snippet = " ".join(
        m["content"] for m in recent_messages if m["role"] == "user"
    )
    rag_query = f"{conversation_snippet} {user_message}".strip()[-500:]
    rag_context = await build_rag_context(rag_query)

    system = SYSTEM_PROMPT.format(today=datetime.utcnow().strftime("%A, %d %B %Y"))
    system += f"\n\nCURRENT CASE CONTEXT:\n{case_context}"
    if rag_context:
        system += f"\n\n{rag_context}"

    messages = [{"role": "system", "content": system}]
    messages += conversation_history[-20:]
    messages.append({"role": "user", "content": user_message})

    # Use gpt-4o when RAG context is present — it follows citation instructions more reliably
    model = "gpt-4o" if rag_context else "gpt-4o-mini"

    response = await get_client().chat.completions.create(
        model=model,
        messages=messages,
        temperature=0.1 if rag_context else 0.4,
    )

    reply = response.choices[0].message.content
    tokens_used = response.usage.total_tokens if response.usage else 0

    updated_history = conversation_history + [
        {"role": "user", "content": user_message},
        {"role": "assistant", "content": reply},
    ]

    return reply, updated_history, tokens_used


async def transcribe_audio(file_path: str) -> str:
    """Transcribe a voice note using Whisper."""
    with open(file_path, "rb") as audio_file:
        transcript = await get_client().audio.transcriptions.create(
            model="whisper-1",
            file=audio_file,
        )
    return transcript.text


async def summarize_document(text: str, case_title: str) -> str:
    """Summarize an uploaded document in the context of a case."""
    response = await get_client().chat.completions.create(
        model="gpt-4o-mini",
        messages=[
            {
                "role": "system",
                "content": "You are a legal assistant. Summarize the following document concisely, extracting key facts, dates, parties, and action items relevant to the case.",
            },
            {
                "role": "user",
                "content": f"Case: {case_title}\n\nDocument content:\n{text[:6000]}",
            },
        ],
        temperature=0.2,
    )
    return response.choices[0].message.content


async def draft_client_email(case: Case, debrief: str) -> dict:
    """Standalone email drafting — returns subject and body."""
    response = await get_client().chat.completions.create(
        model="gpt-4o-mini",
        messages=[
            {
                "role": "system",
                "content": """You are drafting a professional client update email on behalf of a Nigerian lawyer.
The email should be:
- Professional but warm
- Clear and jargon-free (client may not be a lawyer)
- Brief — 150 words max
- End with next steps or next court date if known
Return ONLY valid JSON: {"subject": "...", "body": "..."}""",
            },
            {
                "role": "user",
                "content": f"Case: {case.title}\nClient: {case.client_name}\nWhat happened today:\n{debrief}",
            },
        ],
        temperature=0.3,
        response_format={"type": "json_object"},
    )
    return json.loads(response.choices[0].message.content)
