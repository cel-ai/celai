"""
Level 3 · Conversation state
============================

Every conversation has a key-value state that lives next to its history. Events
and tools read and write it, and the prompt template reads it on every message.

What you learn:
- `async with ctx.state_manager() as state`: load the state, change it, and save
  it when the block ends. If the block raises, nothing is saved.
- Writing state from an event (a message counter) and from a tool (the name).
- State values fill prompt placeholders and win over initial_state defaults.
- /state and /reset all, the built-in commands to inspect and clear it.

The state lives in memory here. Level 5 (05_redis_stores.py) keeps it in Redis.

Requires:
- OPENAI_API_KEY

Run from the repository root:
    poetry run python examples/03_tools_and_state/02_conversation_state.py

Say "Hi, I'm Ana", chat a bit, then type /state.
"""
import sys

from dotenv import load_dotenv
from loguru import logger as log

from cel.assistants.common import Param
from cel.assistants.function_context import FunctionContext
from cel.assistants.macaw.macaw_assistant import MacawAssistant
from cel.assistants.request_context import RequestContext
from cel.connectors.cli.cli_connector import CliConnector
from cel.gateway.message_gateway import MessageGateway, StreamMode
from cel.prompt.prompt_template import PromptTemplate

load_dotenv()

log.remove()
log.add(sys.stderr, level="ERROR")

prompt = PromptTemplate(
    """You are Celia, a friendly assistant.
The customer's name is {customer_name}. If it is unknown, ask for it and save it
with the save_customer_name tool.
This is message number {message_count} of the conversation.""",
    # Defaults, used until the conversation state has a value for the key.
    initial_state={"customer_name": "unknown", "message_count": 0},
)
assistant = MacawAssistant(prompt=prompt)


@assistant.event("message")
async def count_messages(ctx: RequestContext):
    async with ctx.state_manager() as state:
        state["message_count"] = state.get("message_count", 0) + 1
    # The state is saved here, before the LLM compiles the prompt.


@assistant.function("save_customer_name", "Save the customer's name once they tell it", params=[
    Param("name", "string", "The customer's first name", required=True),
])
async def save_customer_name(params: dict, ctx: FunctionContext):
    async with ctx.state_manager() as state:
        state["customer_name"] = params["name"]
    return FunctionContext.response_text(f"Saved. The customer's name is {params['name']}.")


gateway = MessageGateway(assistant=assistant, host="127.0.0.1", port=5004)
gateway.register_connector(CliConnector(stream_mode=StreamMode.FULL))

if __name__ == "__main__":
    gateway.run()
