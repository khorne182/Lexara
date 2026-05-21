import chromadb
from chromadb.config import Settings

client = chromadb.PersistentClient(path="./chroma_db", settings=Settings(anonymized_telemetry=False))
col = client.get_or_create_collection("lexara_legal_knowledge", metadata={"hnsw:space": "cosine"})
count = col.count()
print(f"Total chunks: {count}")

if count > 0:
    all_meta = col.get(include=["metadatas"])
    sources = set(m["source"] for m in all_meta["metadatas"])
    for s in sorted(sources):
        n = sum(1 for m in all_meta["metadatas"] if m["source"] == s)
        print(f"  {s}: {n} chunks")
else:
    print("ChromaDB is EMPTY - PDFs need to be ingested!")
