"""
Level 2 · Dynamic prompts and model settings
============================================

A prompt with placeholders that Cel.ai fills on every message, and explicit
model settings for the assistant.

What you learn:
- PromptTemplate placeholders: {name} is replaced from initial_state.
- initial_state values can be static, or functions evaluated on every message.
  Functions may ask for `lead`, `session_id`, `message` or `state` by naming
  them as parameters.
- MacawSettings: model, temperature, max tokens and history window.

Requires:
- OPENAI_API_KEY

Run from the repository root:
    poetry run python examples/02_prompts_events_commands/01_dynamic_prompt.py

Ask "what time is it?" or "who am I talking to?".
"""
import sys
from datetime import datetime

from dotenv import load_dotenv
from loguru import logger as log

from cel.assistants.macaw.macaw_assistant import MacawAssistant
from cel.assistants.macaw.macaw_settings import MacawSettings
from cel.connectors.cli.cli_connector import CliConnector
from cel.gateway.message_gateway import MessageGateway, StreamMode
from cel.gateway.model.conversation_lead import ConversationLead
from cel.prompt.prompt_template import PromptTemplate

load_dotenv()

# Keep errors only, so the chat stays readable. Cel.ai reports assistants
# without a "message" event handler as an error; this one has none on purpose.
log.remove()
log.add(sys.stderr, level="ERROR", filter=lambda record: record["message"] != "Event message not found")


def current_datetime() -> str:
    return datetime.now().strftime("%A, %Y-%m-%d %H:%M")


def customer_name(lead: ConversationLead) -> str:
    # The lead identifies the conversation: connector, user id, display name...
    # The CLI connector names every user "terminal"; Telegram and WhatsApp use the
    # user's profile name.
    return lead.conversation_from.name or "an unknown customer"


prompt = PromptTemplate(
    """You are {assistant_name}, a travel assistant for {company}.
Now it is {now}. You are talking to {customer_name}.
Answer in the customer's language, in three sentences at most.""",
    initial_state={
        "assistant_name": "Celia",
        "company": "Cel Travel",
        # Functions are called each time the prompt is compiled, so the date is
        # always current.
        "now": current_datetime,
        "customer_name": customer_name,
    },
)

settings = MacawSettings(
    core_model="gpt-4o-mini",
    core_temperature=0.3,
    core_max_tokens=300,
    # How many previous messages the LLM sees on each turn.
    core_history_window_length=10,
)

assistant = MacawAssistant(prompt=prompt, settings=settings)

gateway = MessageGateway(assistant=assistant, host="127.0.0.1", port=5004)
gateway.register_connector(CliConnector(stream_mode=StreamMode.FULL))

if __name__ == "__main__":
    gateway.run()
