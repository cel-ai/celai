"""
Level 7 · Fully local with Ollama
=================================

Run the chat model and the embeddings on your own machine with Ollama: no API
key, and no conversation data leaves your computer.

What you learn:
- llm=ChatOllama with MacawSettings: run MacawAssistant on a local model.
- CachedOllamaEmbedding: local embeddings for MarkdownRAG.
- Local models are smaller: keep prompts short and explicit.

Requires:
- Ollama running locally (https://ollama.com), with the models pulled:
    ollama pull llama3.1
    ollama pull mxbai-embed-large
  OLLAMA_MODEL picks another chat model.
- The LangChain integration, not installed by Cel.ai: `pip install langchain-ollama`
  (or `poetry run pip install langchain-ollama`).

Run from the repository root:
    poetry run python examples/07_llm_providers/02_ollama/assistant.py

Ask: "which payment methods do you accept?", "how do I sell my bitcoin?".
"""
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from langchain_ollama import ChatOllama
from loguru import logger as log

from cel.assistants.macaw.macaw_assistant import MacawAssistant
from cel.assistants.macaw.macaw_settings import MacawSettings
from cel.connectors.cli.cli_connector import CliConnector
from cel.gateway.message_gateway import MessageGateway, StreamMode
from cel.prompt.prompt_template import PromptTemplate
from cel.rag.providers.markdown_rag import MarkdownRAG
from cel.rag.text2vec.cached_ollama import CachedOllamaEmbedding

load_dotenv()

# Keep errors only, so the chat stays readable. Cel.ai reports assistants
# without a "message" event handler as an error; this one has none on purpose.
log.remove()
log.add(sys.stderr, level="ERROR", filter=lambda record: record["message"] != "Event message not found")

model = os.getenv("OLLAMA_MODEL", "llama3.1")

prompt = PromptTemplate(
    "You are Celia, the support assistant of Crypto Inc. Answer only from the "
    "information you are given. Answer in the customer's language, in two sentences at most."
)
assistant = MacawAssistant(
    prompt=prompt,
    llm=ChatOllama,
    settings=MacawSettings(core_model=model, blend_model=model),
)

knowledge = MarkdownRAG(
    "crypto_faq",
    file_path=Path(__file__).parent / "crypto_faq.md",
    text2vec=CachedOllamaEmbedding(model="mxbai-embed-large"),
)
knowledge.load()
assistant.set_rag_retrieval(knowledge)

gateway = MessageGateway(assistant=assistant, host="127.0.0.1", port=5004)
gateway.register_connector(CliConnector(stream_mode=StreamMode.FULL))

if __name__ == "__main__":
    gateway.run()
