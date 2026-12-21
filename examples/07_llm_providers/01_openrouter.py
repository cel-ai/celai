"""
Level 7 · Other models through OpenRouter
=========================================

MacawAssistant uses OpenAI by default. Pass another LangChain chat model, or a
function that builds one, to run it on other providers. OpenRouter gives you hundreds of models (Llama,
Mistral, Claude, Gemini...) behind one OpenAI-compatible API.

What you learn:
- llm=ChatOpenAIOpenRouter: builds the chat model the assistant calls.
- MacawSettings.core_model and blend_model: model names in the provider's
  format. blend_model is used by ctx.blend_message.
- Insights always run on OpenAI (MacawSettings.insights_model). Leave
  insight_targets empty if you have no OpenAI key.

Requires:
- OPENROUTER_API_KEY: https://openrouter.ai/keys
- OPENROUTER_MODEL (optional): any model id from https://openrouter.ai/models.
  Pick one that supports tool calling if your assistant has tools.

Run from the repository root:
    poetry run python examples/07_llm_providers/01_openrouter.py
"""
import os
import sys

from dotenv import load_dotenv
from loguru import logger as log

from cel.assistants.macaw.custom_chat_models.chat_open_router import ChatOpenAIOpenRouter
from cel.assistants.macaw.macaw_assistant import MacawAssistant
from cel.assistants.macaw.macaw_settings import MacawSettings
from cel.connectors.cli.cli_connector import CliConnector
from cel.gateway.message_gateway import MessageGateway, StreamMode
from cel.prompt.prompt_template import PromptTemplate

load_dotenv()

# Keep errors only, so the chat stays readable. Cel.ai reports assistants
# without a "message" event handler as an error; this one has none on purpose.
log.remove()
log.add(sys.stderr, level="ERROR", filter=lambda record: record["message"] != "Event message not found")

model = os.getenv("OPENROUTER_MODEL", "meta-llama/llama-3.3-70b-instruct")

prompt = PromptTemplate("You are Celia, a friendly assistant. Keep answers short and to the point.")
assistant = MacawAssistant(
    prompt=prompt,
    # Not an instance: the assistant calls it with the settings below (model,
    # temperature...) whenever it needs the LLM. It reads OPENROUTER_API_KEY.
    llm=ChatOpenAIOpenRouter,
    settings=MacawSettings(core_model=model, blend_model=model),
)

gateway = MessageGateway(assistant=assistant, host="127.0.0.1", port=5004)
gateway.register_connector(CliConnector(stream_mode=StreamMode.FULL))

if __name__ == "__main__":
    gateway.run()
