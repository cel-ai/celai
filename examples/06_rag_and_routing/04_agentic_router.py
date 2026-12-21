"""
Level 6 · Routing between agents with an LLM
============================================

Let an LLM pick the agent for each message from the recent dialog, when the
choice depends on what the user means rather than on a state flag.

What you learn:
- RouterAssistant with LLMIntentRoutingStrategy: an extra LLM call per
  message reads the recent turns and every agent's name and description, and
  answers with the best agent. The call is awaited, so other conversations
  keep flowing while it runs.
- Names and descriptions matter: the LLM picks from them, so make them short
  and self-explanatory.
- default_assistant and fallback_assistant: the agent used when the LLM is
  not sure or fails.

Compared with logic routing (03_logic_router), routing costs one more LLM call
per message and is not deterministic. Prefer LogicRoutingStrategy when a rule
can decide, and chain both with CascadeRoutingStrategy when you need both
(06_cascade_router.py).

Requires:
- OPENAI_API_KEY

Run from the repository root:
    poetry run python examples/06_rag_and_routing/04_agentic_router.py

Try: "how much money do I have?", then "send 50 dollars to Ana".
"""
import sys

from dotenv import load_dotenv
from loguru import logger as log

from cel import (
    FunctionContext,
    LLMIntentRoutingStrategy,
    MacawAssistant,
    MessageGateway,
    Param,
    PromptTemplate,
    RouterAssistant,
    StreamMode,
)
from cel.connectors import CliConnector
from cel.stores import InMemoryHistoryProvider, InMemoryStateProvider

load_dotenv()

# Keep errors only, so the chat stays readable. Cel.ai reports assistants
# without a "message" event handler as an error; this one has none on purpose.
log.remove()
log.add(sys.stderr, level="ERROR", filter=lambda record: record["message"] != "Event message not found")

history_store = InMemoryHistoryProvider()
state_store = InMemoryStateProvider()

balance_agent = MacawAssistant(
    name="Balance Agent",
    description="Answers questions about account balances",
    prompt=PromptTemplate("You are the balance assistant of Cel Bank. Use get_balance for balances. Keep answers short."),
    history_store=history_store,
    state_store=state_store,
)


@balance_agent.function("get_balance", "Get the balance of the customer's checking account", params=[])
async def get_balance():
    # Demo data. A real agent would call your core banking API here.
    return FunctionContext.response_text("Checking account balance: 1,250.00 USD")


transfer_agent = MacawAssistant(
    name="Transfer Agent",
    description="Sends money to other people",
    prompt=PromptTemplate(
        "You are the transfers assistant of Cel Bank. Collect the amount and the "
        "recipient, confirm them with the customer, then call send_money. Keep answers short."
    ),
    history_store=history_store,
    state_store=state_store,
)


@transfer_agent.function("send_money", "Send money once the customer confirmed amount and recipient", params=[
    Param("amount", "number", "Amount in US dollars", required=True),
    Param("recipient", "string", "Name of the person who receives the money", required=True),
])
async def send_money(params: dict):
    # Demo only: no money moves.
    return FunctionContext.response_text(f"Transfer of {params['amount']} USD to {params['recipient']} completed.")


router = RouterAssistant(
    assistants=[balance_agent, transfer_agent],
    strategy=LLMIntentRoutingStrategy(default_assistant=balance_agent),
    fallback_assistant=balance_agent,
    history_store=history_store,
    state_store=state_store,
    # How many previous turns (user message + reply) the routing LLM reads.
    context_turns=3,
)

gateway = MessageGateway(assistant=router, host="127.0.0.1", port=5004)
gateway.register_connector(CliConnector(stream_mode=StreamMode.FULL))

if __name__ == "__main__":
    gateway.run()
