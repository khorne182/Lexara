import asyncio
import pdfplumber
import logging

logger = logging.getLogger(__name__)


async def extract_pdf_text(file_path: str) -> tuple[str, int]:
    """
    Extract text from a PDF file using pdfplumber.
    Returns (extracted_text, page_count).
    Runs in a thread to avoid blocking the event loop.
    """
    def _extract():
        pages_text = []
        with pdfplumber.open(file_path) as pdf:
            page_count = len(pdf.pages)
            for page in pdf.pages:
                text = page.extract_text()
                if text:
                    pages_text.append(text.strip())
        return "\n\n".join(pages_text), page_count

    try:
        text, pages = await asyncio.to_thread(_extract)
        logger.info(f"PDF extracted: {pages} pages, {len(text)} chars from {file_path}")
        return text, pages
    except Exception as e:
        logger.error(f"PDF extraction failed for {file_path}: {e}")
        return "", 0
