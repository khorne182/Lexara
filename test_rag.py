import asyncio
import os
from dotenv import load_dotenv

load_dotenv()
os.environ["OPENAI_API_KEY"] = os.getenv("OPENAI_API_KEY")

from app.services.rag import build_rag_context, query_knowledge_base

async def test_retrieval():
    query = "What is the timeline for filing a defence after service of writ under the Lagos High Court Rules, please specify the order and rule"
    print(f"Testing direct search for: '{query}'")
    direct_chunks = await query_knowledge_base(query, top_k=5)
    for i, c in enumerate(direct_chunks):
        print(f"[{i}] {c['source']} (score: {c['score']}): {c['text'][:100]}...")

    print("\nTesting full RAG context build:")
    rag_context = await build_rag_context(query)
    print("----- RAG CONTEXT -----")
    print(rag_context)
    print("-----------------------")

if __name__ == "__main__":
    asyncio.run(test_retrieval())
