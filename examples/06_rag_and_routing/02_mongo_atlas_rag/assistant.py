"""
Level 6 · RAG with MongoDB Atlas Vector Search
==============================================

The same knowledge base as 01_markdown_rag, stored in MongoDB Atlas instead of
process memory: every replica shares one vector index, and it survives
restarts.

What you learn:
- AtlasStore: a vector store on an Atlas collection. If the search index does
  not exist, it is created on first start (it can take a minute to be ready).
- Passing your own store and embedding provider to MarkdownRAG. The store and
  the RAG must use the same embeddings, and num_dimensions must match them
  (1536 for text-embedding-3-small).

Requires:
- OPENAI_API_KEY
- MONGO_URI: the connection string of an Atlas cluster, e.g.
  mongodb+srv://<user>:<password>@<cluster>.mongodb.net. Atlas Vector Search
  is not available on a plain local MongoDB.

Run from the repository root:
    poetry run python examples/06_rag_and_routing/02_mongo_atlas_rag/assistant.py
"""
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from loguru import logger as log

from cel.assistants.macaw.macaw_assistant import MacawAssistant
from cel.connectors.cli.cli_connector import CliConnector
from cel.gateway.message_gateway import MessageGateway, StreamMode
from cel.prompt.prompt_template import PromptTemplate
from cel.rag.providers.markdown_rag import MarkdownRAG
from cel.rag.stores.mongo.mongo_store import AtlasStore
from cel.rag.text2vec.cached_openai import CachedOpenAIEmbedding

load_dotenv()

# Keep errors only, so the chat stays readable. Cel.ai reports assistants
# without a "message" event handler as an error; this one has none on purpose.
log.remove()
log.add(sys.stderr, level="ERROR", filter=lambda record: record["message"] != "Event message not found")

KNOWLEDGE_BASE = Path(__file__).parent / "smoothy_kb.md"

prompt = PromptTemplate(
    "You are Celia, the assistant of Smoothy Inc. Answer only from the information "
    "you are given about Smoothy Inc. If it is not there, say you don't know. "
    "Keep answers short."
)
assistant = MacawAssistant(prompt=prompt)

embeddings = CachedOpenAIEmbedding(model="text-embedding-3-small")

store = AtlasStore(
    text2vec_provider=embeddings,
    mongo_uri=os.environ["MONGO_URI"],
    db_name="celai_examples",
    collection_name="smoothy_kb",
    # The index that AtlasStore creates is named "default".
    index_name="default",
    num_dimensions=1536,
)

knowledge = MarkdownRAG("smoothy", file_path=KNOWLEDGE_BASE, split_table_rows=True, text2vec=embeddings, store=store)
# Upserts every piece by id, so loading again on restart does not duplicate them.
knowledge.load()
assistant.set_rag_retrieval(knowledge)

gateway = MessageGateway(assistant=assistant, host="127.0.0.1", port=5004)
gateway.register_connector(CliConnector(stream_mode=StreamMode.FULL))

if __name__ == "__main__":
    gateway.run()
