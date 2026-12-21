"""
Level 5 · Guardrails: moderation and blocklist
==============================================

Screen every incoming message with the OpenAI moderation endpoint, stop flagged
messages before they reach the LLM, and ban users who keep sending them.

What you learn:
- OpenAIEndpointModerationMiddleware: classifies each message and fires the
  on_message_flagged event with the result and a per-user flag count.
- custom_evaluation_function: flag messages with your own thresholds, on top
  of OpenAI's decision.
- Writing your own middleware: an async function that returns False to stop
  the message.
- InMemBlackListMiddleware: rejects banned users before any other work. Use
  RedisBlackListAsyncMiddleware when you run more than one replica.

Requires:
- OPENAI_API_KEY

Run from the repository root:
    poetry run python examples/05_middlewares_and_stores/02_moderation_guardrails.py

Send a few hostile messages: each one gets a warning, and after the third one
you are banned for 5 minutes.
"""
import sys

from dotenv import load_dotenv
from loguru import logger as log
from openai.types.moderation import Moderation

from cel.assistants.base_assistant import BaseAssistant
from cel.assistants.macaw.macaw_assistant import MacawAssistant
from cel.connectors.cli.cli_connector import CliConnector
from cel.gateway.message_gateway import MessageGateway, StreamMode
from cel.gateway.model.base_connector import BaseConnector
from cel.gateway.model.conversation_lead import ConversationLead
from cel.gateway.model.message import Message
from cel.middlewares.in_mem_blacklist import InMemBlackListMiddleware
from cel.middlewares.moderation.moderation_events import ModMiddlewareEvents
from cel.middlewares.moderation.openai_mod_endpoint import OpenAIEndpointModerationMiddleware
from cel.prompt.prompt_template import PromptTemplate

load_dotenv()

# Keep errors only, so the chat stays readable. Cel.ai reports assistants
# without a "message" event handler as an error; this one has none on purpose.
log.remove()
log.add(sys.stderr, level="ERROR", filter=lambda record: record["message"] != "Event message not found")

MAX_FLAGS = 3
BAN_SECONDS = 5 * 60

prompt = PromptTemplate("You are Celia, a friendly assistant. Keep answers short and to the point.")
assistant = MacawAssistant(prompt=prompt)


def stricter_harassment_check(result: Moderation) -> bool:
    # OpenAI flags a category above its own threshold. Lower it for harassment.
    return result.category_scores.harassment > 0.4


blacklist = InMemBlackListMiddleware(reject_message="You have been blocked for a few minutes.")
moderation = OpenAIEndpointModerationMiddleware(custom_evaluation_function=stricter_harassment_check)


async def block_flagged_messages(message: Message, connector: BaseConnector, assistant: BaseAssistant) -> bool:
    # The moderation middleware only reports: it stores its verdict in the message
    # metadata and lets the message through. This middleware stops it.
    if (message.metadata or {}).get("moderation"):
        await connector.send_text_message(message.lead, "Let's keep this conversation respectful.")
        return False
    return True


@assistant.event(ModMiddlewareEvents.on_message_flagged)
async def on_message_flagged(lead: ConversationLead, data: dict):
    # data["count"] is how many flagged messages this user has sent so far.
    if data["count"] >= MAX_FLAGS:
        blacklist.add_to_black_list(lead.get_session_id(), reason="Repeated flagged messages", ttl=BAN_SECONDS)


gateway = MessageGateway(assistant=assistant, host="127.0.0.1", port=5004)
# Order matters: banned users are rejected first, without a moderation call.
gateway.register_middleware(blacklist)
gateway.register_middleware(moderation)
gateway.register_middleware(block_flagged_messages)
gateway.register_connector(CliConnector(stream_mode=StreamMode.FULL))

if __name__ == "__main__":
    gateway.run()
