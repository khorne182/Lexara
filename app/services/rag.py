
import asyncio
import os
import re
import hashlib
import json
import logging
import functools
from pathlib import Path
from typing import Optional

import chromadb
from chromadb.config import Settings
from flashrank import Ranker, RerankRequest
from openai import AsyncOpenAI
import pdfplumber
import tiktoken

logger = logging.getLogger(__name__)

# Lazy-loaded reranker — downloads model on first use (~4MB)
_reranker = None

def _get_reranker() -> Ranker:
    global _reranker
    if _reranker is None:
        _reranker = Ranker(model_name="ms-marco-MiniLM-L-12-v2", cache_dir="/tmp/flashrank")
    return _reranker

# ── Config ────────────────────────────────────────────────────────
KNOWLEDGE_BASE_DIR = Path(os.getenv("KNOWLEDGE_BASE_DIR", "./knowledge_base"))
CHROMA_DIR = Path(os.getenv("CHROMA_DIR", "./chroma_db"))
COLLECTION_NAME = "lexara_legal_knowledge"
EMBEDDING_MODEL = "text-embedding-3-small"
CHUNK_SIZE_TOKENS = 300     # tokens per chunk (more precise than character count)
CHUNK_MAX_CHARS = 1500      # hard character ceiling as safety net
CHUNK_OVERLAP_TOKENS = 50   # overlap between consecutive chunks (for non-structural splits)
TOP_K = 15                  # number of chunks to retrieve per query
MIN_RELEVANCE = 0.40        # minimum cosine similarity (raised from 0.25 to reduce noise)
EMBED_BATCH_SIZE = 100
MAX_EMBED_RETRIES = 3

# tiktoken encoder for the embedding model
_encoder = tiktoken.encoding_for_model(EMBEDDING_MODEL)


# ── Singletons ────────────────────────────────────────────────────

_openai_client: Optional[AsyncOpenAI] = None
_chroma_collection: Optional[chromadb.Collection] = None
_source_list_cache: Optional[list[str]] = None
_source_cache_count: int = 0  # invalidate when chunk count changes


def _get_client() -> AsyncOpenAI:
    """Return a cached AsyncOpenAI client."""
    global _openai_client
    if _openai_client is None:
        _openai_client = AsyncOpenAI(api_key=os.getenv("OPENAI_API_KEY"))
    return _openai_client


def _get_chroma() -> chromadb.Collection:
    """Get or create the ChromaDB collection (singleton)."""
    global _chroma_collection
    if _chroma_collection is None:
        CHROMA_DIR.mkdir(parents=True, exist_ok=True)
        client = chromadb.PersistentClient(
            path=str(CHROMA_DIR),
            settings=Settings(anonymized_telemetry=False),
        )
        _chroma_collection = client.get_or_create_collection(
            name=COLLECTION_NAME,
            metadata={"hnsw:space": "cosine"},
        )
    return _chroma_collection


async def _get_source_list() -> list[str]:
    """
    Return cached list of unique source names in the knowledge base.
    Invalidates when chunk count changes (new ingestion).
    """
    global _source_list_cache, _source_cache_count
    collection = await asyncio.to_thread(_get_chroma)
    count = await asyncio.to_thread(collection.count)

    if _source_list_cache is not None and _source_cache_count == count:
        return _source_list_cache

    if count == 0:
        _source_list_cache = []
        _source_cache_count = 0
        return []

    # Only fetch metadatas — cheaper than full get
    all_meta = await asyncio.to_thread(
        lambda: collection.get(include=["metadatas"])
    )
    _source_list_cache = sorted({m["source"] for m in all_meta["metadatas"]})
    _source_cache_count = count
    return _source_list_cache


# ── Token counting ────────────────────────────────────────────────

def _count_tokens(text: str) -> int:
    return len(_encoder.encode(text))


# ── Structure-aware chunking ─────────────────────────────────────

# Patterns that indicate a new legal structural unit
_LEGAL_BOUNDARY = re.compile(
    r"""
    (?:^|\n)                          # start of text or newline
    \s*                               # optional whitespace
    (?:
        (?:ORDER|PART)\s+[\dIVXivxLCDMlcdm]+  # ORDER 17, PART IV
        | RULE\s+\d+                           # RULE 3
        | (?:Section|Art(?:icle)?)\s+\d+       # Section 42, Article 5
        | \d+\.\s+                             # numbered paragraph: 1. 
        | \([a-z]\)\s+                         # lettered subparagraph: (a)
        | SCHEDULE\s+\w*                       # SCHEDULE, SCHEDULE I
        | CHAPTER\s+[\dIVXivx]+               # CHAPTER 3, CHAPTER IV
    )
    """,
    re.VERBOSE | re.IGNORECASE,
)

# Higher-level headings used to build context prefixes
_HEADING_PATTERN = re.compile(
    r"""
    (?:^|\n)\s*
    (
        (?:ORDER|PART|CHAPTER|SCHEDULE)\s+[\dIVXivxLCDMlcdm]+
        [^\n]{0,120}   # capture the rest of the heading line (up to 120 chars)
    )
    """,
    re.VERBOSE | re.IGNORECASE,
)


def _extract_headings(text: str) -> list[tuple[int, str]]:
    """
    Extract (position, heading_text) pairs for high-level structural markers.
    Used to prepend context to each chunk.
    """
    headings = []
    for m in _HEADING_PATTERN.finditer(text):
        heading = m.group(1).strip()
        headings.append((m.start(), heading))
    return headings


def _current_heading(pos: int, headings: list[tuple[int, str]]) -> str:
    """Return the most recent heading before pos."""
    current = ""
    for hpos, htext in headings:
        if hpos <= pos:
            current = htext
        else:
            break
    return current


def _chunk_text(text: str, source: str) -> list[dict]:
    """
    Split legal text into chunks that respect structural boundaries.

    Strategy:
      1. Split on legal structural markers (ORDER, RULE, Section, etc.)
      2. If a resulting section is too long, sub-split with token-aware overlap.
      3. Prepend the parent heading to each chunk for embedding context.

    Returns list of {text, source, chunk_index, heading, embed_text}.
    """
    text = text.strip()
    if not text:
        return []

    headings = _extract_headings(text)

    # Split text at structural boundaries
    split_points = [0]
    for m in _LEGAL_BOUNDARY.finditer(text):
        pos = m.start()
        if pos > 0 and pos not in split_points:
            split_points.append(pos)
    split_points.append(len(text))

    raw_sections: list[tuple[int, str]] = []
    for i in range(len(split_points) - 1):
        start = split_points[i]
        end = split_points[i + 1]
        section = text[start:end].strip()
        if section:
            raw_sections.append((start, section))

    # Now build chunks, sub-splitting sections that are too long
    chunks = []
    chunk_index = 0

    for sec_pos, section in raw_sections:
        heading = _current_heading(sec_pos, headings)

        if _count_tokens(section) <= CHUNK_SIZE_TOKENS and len(section) <= CHUNK_MAX_CHARS:
            # Fits in one chunk
            embed_text = f"[{source} | {heading}]\n{section}" if heading else f"[{source}]\n{section}"
            chunks.append({
                "text": section,
                "source": source,
                "chunk_index": chunk_index,
                "heading": heading,
                "embed_text": embed_text,
            })
            chunk_index += 1
        else:
            # Sub-split long sections with overlap
            sub_chunks = _subsplit(section, source, heading, chunk_index)
            chunks.extend(sub_chunks)
            chunk_index += len(sub_chunks)

    return chunks


def _subsplit(text: str, source: str, heading: str, start_index: int) -> list[dict]:
    """
    Token-aware sub-splitting for sections that exceed the chunk size.
    Uses sentence boundaries where possible, with overlap.
    """
    # Split into sentences (handles legal numbering like (a), (i), etc.)
    sentences = re.split(r'(?<=[.;])\s+(?=[A-Z(0-9])', text)

    chunks = []
    current_tokens = 0
    current_parts: list[str] = []
    overlap_buffer: list[str] = []

    for sentence in sentences:
        sent_tokens = _count_tokens(sentence)

        if current_tokens + sent_tokens > CHUNK_SIZE_TOKENS and current_parts:
            # Flush current chunk
            chunk_text = " ".join(current_parts)
            embed_text = f"[{source} | {heading}]\n{chunk_text}" if heading else f"[{source}]\n{chunk_text}"
            chunks.append({
                "text": chunk_text,
                "source": source,
                "chunk_index": start_index + len(chunks),
                "heading": heading,
                "embed_text": embed_text,
            })

            # Start next chunk with overlap from last N sentences
            current_parts = list(overlap_buffer)
            current_tokens = sum(_count_tokens(s) for s in current_parts)

        current_parts.append(sentence)
        current_tokens += sent_tokens

        # Maintain overlap buffer (last few sentences worth CHUNK_OVERLAP_TOKENS tokens)
        overlap_buffer.append(sentence)
        while (
            len(overlap_buffer) > 1
            and sum(_count_tokens(s) for s in overlap_buffer) > CHUNK_OVERLAP_TOKENS
        ):
            overlap_buffer.pop(0)

    # Final chunk
    if current_parts:
        chunk_text = " ".join(current_parts)
        embed_text = f"[{source} | {heading}]\n{chunk_text}" if heading else f"[{source}]\n{chunk_text}"
        chunks.append({
            "text": chunk_text,
            "source": source,
            "chunk_index": start_index + len(chunks),
            "heading": heading,
            "embed_text": embed_text,
        })

    return chunks


# ── Embedding with retries ────────────────────────────────────────

async def _embed_texts(texts: list[str]) -> list[list[float]]:
    """Embed a list of texts with exponential backoff retry."""
    client = _get_client()

    for attempt in range(MAX_EMBED_RETRIES):
        try:
            response = await client.embeddings.create(
                model=EMBEDDING_MODEL,
                input=texts,
            )
            return [item.embedding for item in response.data]
        except Exception as e:
            if attempt == MAX_EMBED_RETRIES - 1:
                logger.error(f"Embedding failed after {MAX_EMBED_RETRIES} attempts: {e}")
                raise
            wait = 2 ** attempt
            logger.warning(f"Embedding attempt {attempt + 1} failed: {e}. Retrying in {wait}s...")
            await asyncio.sleep(wait)


# ── Ingestion ─────────────────────────────────────────────────────

def _doc_id(source: str, chunk_index: int) -> str:
    """Generate a stable ID for a chunk."""
    return hashlib.sha256(f"{source}:{chunk_index}".encode()).hexdigest()[:32]


async def ingest_pdf(pdf_path: str | Path, document_name: str = None) -> int:
    """
    Ingest a PDF into the knowledge base.
    Returns the number of chunks added.
    Skips if already ingested (idempotent).
    """
    pdf_path = Path(pdf_path)
    if not pdf_path.exists():
        logger.error(f"PDF not found: {pdf_path}")
        return 0

    source = document_name or pdf_path.stem.replace("_", " ").title()
    logger.info(f"Ingesting: {source}")

    # Extract text
    def _extract():
        pages = []
        with pdfplumber.open(pdf_path) as pdf:
            for page in pdf.pages:
                text = page.extract_text()
                if text:
                    pages.append(text.strip())
        return "\n\n".join(pages)

    full_text = await asyncio.to_thread(_extract)

    if not full_text.strip():
        logger.warning(f"No text extracted from {pdf_path}")
        return 0

    chunks = _chunk_text(full_text, source)
    if not chunks:
        return 0

    collection = await asyncio.to_thread(_get_chroma)

    # Check which chunks already exist
    all_ids = [_doc_id(source, c["chunk_index"]) for c in chunks]
    existing_ids = set()
    try:
        existing = await asyncio.to_thread(
            lambda _ids=all_ids: collection.get(ids=_ids)
        )
        existing_ids = set(existing["ids"])
    except Exception:
        pass

    new_chunks = [c for c in chunks if _doc_id(source, c["chunk_index"]) not in existing_ids]

    if not new_chunks:
        logger.info(f"'{source}' already fully ingested ({len(chunks)} chunks).")
        return 0

    # Embed in batches — use embed_text (with context prefix) for better retrieval
    total_added = 0

    for i in range(0, len(new_chunks), EMBED_BATCH_SIZE):
        batch = new_chunks[i:i + EMBED_BATCH_SIZE]
        # Embed the context-enriched text, not the raw text
        embed_texts = [c["embed_text"] for c in batch]
        embeddings = await _embed_texts(embed_texts)

        batch_ids = [_doc_id(c["source"], c["chunk_index"]) for c in batch]
        batch_documents = [c["text"] for c in batch]
        batch_metadatas = [
            {
                "source": c["source"],
                "chunk_index": c["chunk_index"],
                "heading": c.get("heading", ""),
            }
            for c in batch
        ]

        # Fix: early-bind all variables to avoid late-binding closure bug
        await asyncio.to_thread(
            lambda _ids=batch_ids, _emb=embeddings, _docs=batch_documents, _meta=batch_metadatas: (
                collection.add(
                    ids=_ids,
                    embeddings=_emb,
                    documents=_docs,
                    metadatas=_meta,
                )
            )
        )
        total_added += len(batch)
        logger.info(f"  Embedded {total_added}/{len(new_chunks)} chunks...")

    # Invalidate source list cache after ingestion
    global _source_list_cache
    _source_list_cache = None

    logger.info(f"Ingested '{source}': {total_added} new chunks.")
    return total_added


async def ingest_all() -> dict:
    """
    Scan the knowledge_base/ directory and ingest all PDFs.
    Returns summary of what was processed.
    """
    KNOWLEDGE_BASE_DIR.mkdir(parents=True, exist_ok=True)
    pdfs = list(KNOWLEDGE_BASE_DIR.glob("*.pdf"))

    if not pdfs:
        logger.warning(
            f"No PDFs found in {KNOWLEDGE_BASE_DIR}. "
            "Add legal documents (High Court Rules, Constitution, etc.) to knowledge_base/"
        )
        return {"total_pdfs": 0, "total_chunks": 0}

    total_chunks = 0
    results = {}

    for pdf in pdfs:
        doc_name = pdf.stem.replace("_", " ").replace("-", " ").title()
        chunks_added = await ingest_pdf(pdf, doc_name)
        results[doc_name] = chunks_added
        total_chunks += chunks_added

    return {"total_pdfs": len(pdfs), "total_chunks": total_chunks, "documents": results}


# ── Retrieval ─────────────────────────────────────────────────────

async def query_knowledge_base(
    query: str,
    top_k: int = TOP_K,
    source_filter: str = None,
) -> list[dict]:
    """
    Search the knowledge base for chunks relevant to the query.
    Returns list of {text, source, heading, score, chunk_id}.
    """
    collection = await asyncio.to_thread(_get_chroma)
    count = await asyncio.to_thread(collection.count)
    if count == 0:
        return []

    query_embedding = await _embed_texts([query])
    where_clause = {"source": source_filter} if source_filter else None

    results = await asyncio.to_thread(
        lambda _qe=query_embedding, _n=min(top_k, count), _w=where_clause: collection.query(
            query_embeddings=_qe,
            n_results=_n,
            where=_w,
            include=["documents", "metadatas", "distances"],
        )
    )

    chunks = []
    for doc_id, doc, meta, dist in zip(
        results["ids"][0],
        results["documents"][0],
        results["metadatas"][0],
        results["distances"][0],
    ):
        # ChromaDB cosine distance: 0 = identical, 2 = opposite
        similarity = 1 - (dist / 2)
        if similarity >= MIN_RELEVANCE:
            chunks.append({
                "text": doc,
                "source": meta.get("source", "Unknown"),
                "heading": meta.get("heading", ""),
                "score": round(similarity, 3),
                "chunk_id": doc_id,  # stable ID for deduplication
            })

    return chunks


async def build_rag_context(query: str) -> str:
    """
    Build a context string from relevant knowledge base chunks.

    Improvements over original:
      - Natural-language query expansion (matches embedding similarity better)
      - Deduplication by chunk_id (not text prefix)
      - Weighted scoring: original query results boosted
      - Keyword boost for exact statutory references
      - Source list cached to avoid full metadata scan
    """
    collection = await asyncio.to_thread(_get_chroma)
    count = await asyncio.to_thread(collection.count)
    if count == 0:
        return ""

    sources = await _get_source_list()

    # Generate expanded queries using the LLM
    queries = [query]
    source_filter = None

    try:
        client = _get_client()
        expansion = await client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {
                    "role": "system",
                    "content": f"""You are helping search Nigerian legal documents using SEMANTIC VECTOR SEARCH.
Available documents:
{json.dumps(sources, indent=2)}

IMPORTANT: Queries are matched by meaning (embedding similarity), NOT keywords.
Write queries as natural-language questions or descriptions — the way a lawyer 
would describe what they're looking for.

Bad (keyword-style):  "ORDER 17 pleadings defence 42 days"
Good (natural-language): "What is the time limit for a defendant to file a statement of defence after being served?"

Rules:
1. Generate 3 natural-language search queries that rephrase the user's question 
   from different angles (synonyms, related concepts, broader/narrower scope).
2. If the user mentions a specific Act, Court, or jurisdiction, set source_filter 
   to the EXACT name from the document list above. Otherwise null.
3. Include one query that uses the specific legal terminology (e.g., "originating 
   process", "motion on notice") since the chunks contain that language.

Return ONLY valid JSON, no markdown fences:
{{"queries": ["query 1", "query 2", "query 3"], "source_filter": "Exact Document Name" | null}}"""
                },
                {"role": "user", "content": query}
            ],
            temperature=0.1,
            max_tokens=200,
        )

        raw = expansion.choices[0].message.content.strip()
        # Strip markdown fences if present
        raw = re.sub(r"^(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*$", "", raw)

        expanded = json.loads(raw)
        queries = [query] + expanded.get("queries", [])[:3]
        source_filter = expanded.get("source_filter")
        if source_filter not in sources:
            if source_filter:
                logger.info(f"RAG: LLM suggested source '{source_filter}' not in {sources}, ignoring filter.")
            source_filter = None
    except json.JSONDecodeError as e:
        logger.warning(f"RAG expansion returned invalid JSON: {e}. Using original query only.")
    except Exception as e:
        logger.error(f"RAG expansion error: {e}")

    # Search with all queries, deduplicate by chunk_id
    seen_ids: set[str] = set()
    all_chunks: list[dict] = []

    for qi, q in enumerate(queries):
        chunks = await query_knowledge_base(q, top_k=TOP_K, source_filter=source_filter)
        for c in chunks:
            if c["chunk_id"] not in seen_ids:
                seen_ids.add(c["chunk_id"])
                # Boost original query results — they're the most directly relevant
                if qi == 0:
                    c["score"] = min(1.0, c["score"] + 0.05)
                all_chunks.append(c)

    # Keyword boost: exact statutory references in the query get a bump
    boost_terms = []
    boost_terms += re.findall(r'\d+\s*days?', query.lower())
    boost_terms += re.findall(r'order\s*\d+', query.lower())
    boost_terms += re.findall(r'rule\s*\d+', query.lower())
    boost_terms += re.findall(r'section\s*\d+', query.lower())
    boost_terms += re.findall(r'part\s+[ivxlcdm]+', query.lower())

    if boost_terms:
        for chunk in all_chunks:
            for term in boost_terms:
                if term in chunk["text"].lower():
                    chunk["score"] = min(1.0, chunk["score"] + 0.08)

    # Sort by bi-encoder score and take top 20 candidates for reranking
    all_chunks.sort(key=lambda x: x["score"], reverse=True)
    candidates = all_chunks[:20]

    if not candidates:
        logger.info(f"RAG: no relevant chunks found for query: {query[:80]}")
        return ""

    # Rerank with cross-encoder for precise relevance ordering
    # Use the original user query (not the expanded one) for reranking
    original_query = queries[0] if queries else query
    try:
        ranker = await asyncio.to_thread(_get_reranker)
        rerank_request = RerankRequest(
            query=original_query,
            passages=[{"id": i, "text": c["text"]} for i, c in enumerate(candidates)]
        )
        reranked = await asyncio.to_thread(ranker.rerank, rerank_request)
        # Rebuild list in reranked order, keeping top 6
        top_chunks = [candidates[r["id"]] for r in reranked[:6]]
        logger.info(f"RAG: reranked to top 6 from {len(candidates)} candidates")
    except Exception as e:
        logger.warning(f"Reranker failed, falling back to bi-encoder order: {e}")
        top_chunks = candidates[:8]

    logger.info(
        f"RAG: final {len(top_chunks)} chunks (source_filter={source_filter})"
    )
    for c in top_chunks[:5]:
        logger.info(f"  [{c['score']:.2f}] {c['source']} | {c.get('heading', '')}: {c['text'][:80]}...")

    lines = ["RELEVANT LEGAL KNOWLEDGE (use this text directly in your answer):\n"]
    for chunk in top_chunks:
        heading_info = f" | {chunk['heading']}" if chunk.get("heading") else ""
        lines.append(f"[Source: {chunk['source']}{heading_info} | Relevance: {chunk['score']}]")
        lines.append(chunk["text"])
        lines.append("")

    return "\n".join(lines)


# ── Stats ─────────────────────────────────────────────────────────

async def get_kb_stats() -> dict:
    """Return knowledge base statistics."""
    collection = await asyncio.to_thread(_get_chroma)
    count = await asyncio.to_thread(collection.count)
    sources = await _get_source_list()

    return {
        "total_chunks": count,
        "documents": sources,
        "embedding_model": EMBEDDING_MODEL,
        "chunk_size_tokens": CHUNK_SIZE_TOKENS,
        "min_relevance": MIN_RELEVANCE,
    }