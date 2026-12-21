"""
Level 4 · One assistant, many channels
======================================

Register several connectors on one gateway: the same assistant answers on
Telegram and on WhatsApp, and each conversation keeps its own history and state.

What you learn:
- register_connector, once per channel.
- Each connector adds its own webhook routes to the same server.
- The lead class tells you which channel a message came from (TelegramLead,
  WhatsappLead...), so you can adapt the prompt or the flow per channel.

Requires:
- OPENAI_API_KEY
- TELEGRAM_TOKEN
- WHATSAPP_TOKEN, WHATSAPP_PHONE_NUMBER_ID, WHATSAPP_APP_SECRET, WHATSAPP_VERIFY_TOKEN
  (see 02_whatsapp_assistant.py for where to find them).
- WEBHOOK_URL, or NGROK_AUTHTOKEN plus `pip install ngrok`.

Run from the repository root:
    poetry run python examples/04_connectors/04_omnichannel.py
"""
import os

from dotenv import load_dotenv

from cel.assistants.macaw.macaw_assistant import MacawAssistant
from cel.connectors.telegram.model.telegram_lead import TelegramLead
from cel.connectors.telegram.telegram_connector import TelegramConnector
from cel.connectors.whatsapp.deduplication import InMemoryDeduplicator
from cel.connectors.whatsapp.model.whatsapp_lead import WhatsappLead
from cel.connectors.whatsapp.whatsapp_connector import WhatsappConnector
from cel.gateway.message_gateway import MessageGateway, StreamMode
from cel.gateway.model.conversation_lead import ConversationLead
from cel.prompt.prompt_template import PromptTemplate

load_dotenv()


def channel_name(lead: ConversationLead) -> str:
    if isinstance(lead, WhatsappLead):
        return "WhatsApp"
    if isinstance(lead, TelegramLead):
        return "Telegram"
    return "chat"


prompt = PromptTemplate(
    """You are Celia, a friendly assistant. You are talking on {channel}.
Use the formatting that {channel} supports and keep answers short.""",
    initial_state={"channel": channel_name},
)
assistant = MacawAssistant(prompt=prompt)

webhook_url = os.getenv("WEBHOOK_URL")

gateway = MessageGateway(
    assistant=assistant,
    webhook_url=webhook_url,
    host="127.0.0.1",
    port=5004,
    delivery_rate_control=True,
)

# Telegram registers its webhook at startup, using the gateway's public URL.
gateway.register_connector(TelegramConnector(token=os.environ["TELEGRAM_TOKEN"], stream_mode=StreamMode.SENTENCE))

# WhatsApp listens on <public URL>/whatsapp/, the callback URL you set in Meta.
gateway.register_connector(WhatsappConnector(
    token=os.environ["WHATSAPP_TOKEN"],
    phone_number_id=os.environ["WHATSAPP_PHONE_NUMBER_ID"],
    verify_token=os.environ["WHATSAPP_VERIFY_TOKEN"],
    app_secret=os.environ["WHATSAPP_APP_SECRET"],
    ssl=True,
    deduplicator=InMemoryDeduplicator(),
    stream_mode=StreamMode.SENTENCE,
))

if __name__ == "__main__":
    gateway.run(enable_ngrok=not webhook_url)
