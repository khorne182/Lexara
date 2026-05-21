import asyncio
import logging
import os
from dotenv import load_dotenv

load_dotenv()

os.environ["OAUTHLIB_INSECURE_TRANSPORT"] = "1"

from telegram.ext import ApplicationBuilder
from app.models.db import init_db
from app.handlers.bot import register_handlers
from app.services.scheduler import start_scheduler, set_bot as scheduler_set_bot
from app.api import app as fastapi_app, set_bot as api_set_bot
import uvicorn

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)


async def run_bot():
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        raise ValueError("TELEGRAM_BOT_TOKEN not set in .env")

    application = ApplicationBuilder().token(token).build()
    register_handlers(application)

    scheduler_set_bot(application.bot)
    api_set_bot(application.bot)   # give API access to bot for notifications
    start_scheduler()

    logger.info("Starting Lexara bot (polling)...")
    await application.initialize()
    await application.start()
    await application.updater.start_polling(drop_pending_updates=True)
    return application


async def run_api():
    config = uvicorn.Config(
        fastapi_app,
        host="0.0.0.0",
        port=int(os.getenv("PORT", 8000)),
        log_level="warning",
    )
    server = uvicorn.Server(config)
    await server.serve()


async def main():
    await init_db()
    logger.info("Database initialized.")

    # Auto-ingest knowledge base documents on startup
    try:
        from app.services.rag import ingest_all
        from pathlib import Path
        kb_dir = Path(os.getenv("KNOWLEDGE_BASE_DIR", "./knowledge_base"))
        if kb_dir.exists() and any(kb_dir.glob("*.pdf")):
            logger.info("Knowledge base PDFs found — ingesting...")
            result = await ingest_all()
            logger.info(f"RAG ready: {result['total_pdfs']} docs, {result['total_chunks']} new chunks.")
        else:
            logger.info("No PDFs in knowledge_base/ — RAG will return no context until documents are added.")
    except Exception as e:
        logger.warning(f"RAG ingestion skipped: {e}")

    bot_app = await run_bot()

    try:
        await run_api()
    finally:
        await bot_app.updater.stop()
        await bot_app.stop()
        await bot_app.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
