"""
Level 6 · RAG: answer from your own documents
=============================================

Load a Markdown knowledge base, and let the assistant retrieve the relevant
pieces of it on every message.

What you learn:
- MarkdownRAG: splits a Markdown file by headings (and table rows with
  split_table_rows=True), embeds each piece and stores it in a vector store.
- assistant.set_rag_retrieval: the closest pieces to each message are added to
  the LLM context. MacawSettings.core_rag_knn sets how many.
- The defaults: OpenAI embeddings cached on disk, and an in-process Chroma
  vector store. 02_mongo_atlas_rag replaces the store.

Requires:
- OPENAI_API_KEY

Run from the repository root:
    poetry run python examples/06_rag_and_routing/01_markdown_rag/assistant.py

Ask: "how much is the green detox?", "are you open on Sunday?", "do you have
vegan options?".
"""
import sys
from pathlib import Path

from dotenv import load_dotenv
from loguru import logger as log

from cel.assistants.macaw.macaw_assistant import MacawAssistant
from cel.assistants.macaw.macaw_settings import MacawSettings
from cel.connectors.cli.cli_connector import CliConnector
from cel.gateway.message_gateway import MessageGateway, StreamMode
from cel.prompt.prompt_template import PromptTemplate
from cel.rag.providers.markdown_rag import MarkdownRAG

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
assistant = MacawAssistant(prompt=prompt, settings=MacawSettings(core_rag_knn=3))

# Each table row becomes its own piece, so a question about one smoothie
# retrieves that row instead of the whole menu.
knowledge = MarkdownRAG("smoothy", file_path=KNOWLEDGE_BASE, split_table_rows=True)
# Embeds the file once at startup. Embeddings are cached, so restarts are fast.
knowledge.load()
assistant.set_rag_retrieval(knowledge)

gateway = MessageGateway(assistant=assistant, host="127.0.0.1", port=5004)
gateway.register_connector(CliConnector(stream_mode=StreamMode.FULL))

if __name__ == "__main__":
    gateway.run()
