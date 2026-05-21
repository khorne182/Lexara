"""
Run this script to ingest legal documents into the RAG knowledge base.
Usage:
  uv run python ingest.py                    # ingest all PDFs in knowledge_base/
  uv run python ingest.py path/to/file.pdf   # ingest a specific PDF
  uv run python ingest.py --stats            # show knowledge base stats
"""
import asyncio
import sys
import os
from dotenv import load_dotenv
from pathlib import Path

load_dotenv()
os.environ.setdefault("KNOWLEDGE_BASE_DIR", "./knowledge_base")
os.environ.setdefault("CHROMA_DIR", "./chroma_db")


async def main():
    from app.services.rag import ingest_pdf, ingest_all, get_kb_stats

    args = sys.argv[1:]

    if "--stats" in args:
        stats = await get_kb_stats()
        print(f"\n📚 Knowledge Base Stats")
        print(f"   Total chunks: {stats['total_chunks']:,}")
        print(f"   Embedding model: {stats['embedding_model']}")
        print(f"   Documents ({len(stats['documents'])}):")
        for doc in stats["documents"]:
            print(f"     • {doc}")
        return

    if args and not args[0].startswith("--"):
        # Ingest specific file
        pdf_path = Path(args[0])
        if not pdf_path.exists():
            print(f"❌ File not found: {pdf_path}")
            sys.exit(1)
        doc_name = " ".join(args[1:]) if len(args) > 1 else None
        print(f"Ingesting: {pdf_path}")
        chunks = await ingest_pdf(pdf_path, doc_name)
        print(f"✅ Done. {chunks} new chunks added.")
    else:
        # Ingest all
        kb_dir = Path(os.getenv("KNOWLEDGE_BASE_DIR", "./knowledge_base"))
        pdfs = list(kb_dir.glob("*.pdf"))
        if not pdfs:
            print(f"\n⚠️  No PDFs found in {kb_dir}/")
            print("Add your legal documents and run again.")
            print("\nSuggested documents:")
            print("  • oyo_state_high_court_civil_procedure_rules.pdf")
            print("  • constitution_of_nigeria_1999.pdf")
            print("  • evidence_act_2011.pdf")
            print("  • companies_and_allied_matters_act.pdf")
            print("  • criminal_procedure_code.pdf")
            return

        print(f"\nFound {len(pdfs)} PDFs. Ingesting...")
        result = await ingest_all()
        print(f"\n✅ Complete.")
        print(f"   PDFs processed: {result['total_pdfs']}")
        print(f"   New chunks added: {result['total_chunks']}")


if __name__ == "__main__":
    asyncio.run(main())
