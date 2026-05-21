import asyncio
import os
from dotenv import load_dotenv

load_dotenv()
os.environ["OPENAI_API_KEY"] = os.getenv("OPENAI_API_KEY")

from app.services.rag import build_rag_context

async def test_retrieval():
    query = "What is the timeline for filing a defence after service of writ under the Lagos High Court Rules, please specify the order and rule"
    print("Testing full RAG context build:")
    rag_context = await build_rag_context(query)
    
    if "42 days" in rag_context or "Statement of Defence" in rag_context:
        print("SUCCESS! Found 42 days or Statement of Defence in context.")
        # Only print the chunk with 42 days
        chunks = rag_context.split("]")
        for chunk in chunks:
            if "42 days" in chunk.lower() or "defence" in chunk.lower():
                print(chunk[:150])
    else:
        print("FAILED: Did not find the required info in context.")

if __name__ == "__main__":
    asyncio.run(test_retrieval())
