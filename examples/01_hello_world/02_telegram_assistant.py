"""
Level 1 · Hello World on Telegram
=================================

The same assistant as 01_cli_assistant.py, now reachable from a Telegram chat.
Moving to a new channel only changes the connector: the assistant stays the same.

What you learn:
- TelegramConnector and how Telegram delivers messages through a webhook.
- Exposing the gateway on a public HTTPS URL, with your own WEBHOOK_URL or the
  built-in ngrok tunnel.
- StreamMode.SENTENCE and delivery_rate_control for a natural chat rhythm.

Requires:
- OPENAI_API_KEY
- TELEGRAM_TOKEN: create a bot with @BotFather (https://t.me/botfather).
- One of:
    - WEBHOOK_URL: a public HTTPS URL that forwards to http://127.0.0.1:5004.
    - NGROK_AUTHTOKEN, plus `pip install ngrok`: Cel.ai opens the tunnel for you.

Run from the repository root:
    poetry run python examples/01_hello_world/02_telegram_assistant.py

Then open your bot in Telegram and say hi.
"""
import os

from dotenv import load_dotenv

from cel.assistants.macaw.macaw_assistant import MacawAssistant
from cel.connectors.telegram.telegram_connector import TelegramConnector
from cel.gateway.message_gateway import MessageGateway, StreamMode
from cel.prompt.prompt_template import PromptTemplate

load_dotenv()

prompt = PromptTemplate("You are Celia, a friendly assistant. Keep answers short and to the point.")

assistant = MacawAssistant(prompt=prompt)

# Telegram pushes every message to a webhook, so the gateway needs a public HTTPS URL.
# With WEBHOOK_URL unset, gateway.run(enable_ngrok=True) creates one with ngrok.
webhook_url = os.getenv("WEBHOOK_URL")

gateway = MessageGateway(
    assistant=assistant,
    webhook_url=webhook_url,
    host="127.0.0.1",
    port=5004,
    # Waits between sentences, proportionally to their length, like a person typing.
    # It only applies to connectors in StreamMode.SENTENCE.
    delivery_rate_control=True,
)

telegram = TelegramConnector(
    token=os.environ["TELEGRAM_TOKEN"],
    # SENTENCE sends each sentence as soon as the LLM completes it, instead of
    # waiting for the whole reply (StreamMode.FULL).
    stream_mode=StreamMode.SENTENCE,
)
gateway.register_connector(telegram)

if __name__ == "__main__":
    gateway.run(enable_ngrok=not webhook_url)
