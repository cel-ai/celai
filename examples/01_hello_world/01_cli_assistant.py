"""
Level 1 · Hello World in your terminal
======================================

The smallest useful Cel.ai program: an LLM assistant you chat with from the
terminal. No webhooks, no bot tokens, no public URL.

What you learn:
- MacawAssistant: Cel.ai's LangChain-based assistant (OpenAI by default).
- PromptTemplate: the system prompt of the assistant.
- MessageGateway: the hub that moves messages between connectors and the assistant.
- CliConnector: a connector that reads your input from stdin and prints the replies.

Requires:
- OPENAI_API_KEY

Run from the repository root:
    poetry run python examples/01_hello_world/01_cli_assistant.py

Type after "User:" and press Enter. Press Ctrl+C to quit.
"""
import sys

from dotenv import load_dotenv
from loguru import logger as log

from cel.assistants.macaw.macaw_assistant import MacawAssistant
from cel.connectors.cli.cli_connector import CliConnector
from cel.gateway.message_gateway import MessageGateway, StreamMode
from cel.prompt.prompt_template import PromptTemplate

# Loads OPENAI_API_KEY from a .env file in this folder or any parent folder.
load_dotenv()

# Cel.ai logs at DEBUG level by default. Keep errors only, so the chat stays readable.
# Cel.ai reports assistants without a "message" event handler as an error; this
# one has none on purpose.
log.remove()
log.add(sys.stderr, level="ERROR", filter=lambda record: record["message"] != "Event message not found")

prompt = PromptTemplate("You are Celia, a friendly assistant. Keep answers short and to the point.")

assistant = MacawAssistant(prompt=prompt)

# The gateway runs a FastAPI server, receives messages from the registered connectors,
# runs them through middlewares and streams the assistant's reply back to the user.
gateway = MessageGateway(assistant=assistant, host="127.0.0.1", port=5004)

# StreamMode.FULL prints each reply in one piece, once the LLM has finished it.
gateway.register_connector(CliConnector(stream_mode=StreamMode.FULL))

if __name__ == "__main__":
    gateway.run()
