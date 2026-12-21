"""
Level 6 · Sticky agents with explicit handoff
=============================================

Keep the conversation with the agent that is talking to the user, and move it
only when that agent decides to transfer it. Short replies such as "250000" or
"yes" always reach the agent that asked the question.

What you learn:
- StickyAgentStrategy: routes to the active agent until a handoff. Its
  initial strategy picks the first agent of a conversation.
- FallbackRoutingStrategy: always decides; here it starts every conversation
  at the front desk.
- router.add_handoff_tool(): gives every agent a request_transfer tool. The
  agent calls it, says goodbye, and the next message goes to the new agent.
  The reply in progress always ends with the agent that started it.
- @router.event("route"): observe every routing decision (agent, reason,
  confidence), e.g. for logs or metrics.

Compared with 03_logic_router, nothing outside the agents decides when to
switch: the agents hand off to each other.

Requires:
- OPENAI_API_KEY

Run from the repository root:
    poetry run python examples/06_rag_and_routing/05_sticky_handoff.py

Try: "I want a mortgage", answer the mortgage agent's questions, then "I also
lost my card". /route shows the active agent, /reset all starts over.
"""
import sys

from dotenv import load_dotenv
from loguru import logger as log

from cel import (
    FallbackRoutingStrategy,
    FunctionContext,
    MacawAssistant,
    MessageGateway,
    Param,
    PromptTemplate,
    RouterAssistant,
    StickyAgentStrategy,
    StreamMode,
)
from cel.connectors import CliConnector
from cel.stores import InMemoryHistoryProvider, InMemoryStateProvider

load_dotenv()

# Keep errors only, so the chat stays readable. Cel.ai reports assistants
# without a "message" event handler as an error; these have none on purpose.
log.remove()
log.add(sys.stderr, level="ERROR", filter=lambda record: record["message"] != "Event message not found")

history_store = InMemoryHistoryProvider()
state_store = InMemoryStateProvider()


def build_agent(name: str, description: str, prompt: str) -> MacawAssistant:
    return MacawAssistant(
        name=name,
        description=description,
        prompt=PromptTemplate(prompt + " Keep answers short."),
        history_store=history_store,
        state_store=state_store,
    )


front_desk = build_agent(
    "Front Desk",
    "Greets customers and finds out what they need",
    "You are the front desk of Cel Bank. Find out what the customer needs and "
    "transfer them with request_transfer: mortgages to Mortgage Agent, cards to Cards Agent.",
)
mortgage_agent = build_agent(
    "Mortgage Agent",
    "Prequalifies customers for a mortgage",
    "You are the mortgage assistant of Cel Bank. Ask, one at a time, for the "
    "price of the home, the down payment and the yearly income, then give a rough "
    "prequalification. For anything else, transfer to the right agent with request_transfer.",
)
cards_agent = build_agent(
    "Cards Agent",
    "Blocks lost or stolen cards and answers card questions",
    "You are the cards assistant of Cel Bank. Use block_card when a card is lost "
    "or stolen. For anything else, transfer to the right agent with request_transfer.",
)


@cards_agent.function("block_card", "Block the customer's card", params=[
    Param("last_digits", "string", "Last 4 digits of the card", required=True),
])
async def block_card(params: dict):
    # Demo only: no card is blocked.
    return FunctionContext.response_text(f"Card ending in {params['last_digits']} is blocked.")


router = RouterAssistant(
    assistants=[front_desk, mortgage_agent, cards_agent],
    strategy=StickyAgentStrategy(initial=FallbackRoutingStrategy(front_desk)),
    history_store=history_store,
    state_store=state_store,
    # Forget the active agent after 30 minutes without messages.
    session_timeout=30 * 60,
)
# Call it after the agents are complete: each one can transfer to the others.
router.add_handoff_tool()


@router.event("route")
async def on_route(data: dict):
    print(f"   [route] {data['previous_agent']} -> {data['assistant']} ({data['reason']})")


gateway = MessageGateway(assistant=router, host="127.0.0.1", port=5004)
gateway.register_connector(CliConnector(stream_mode=StreamMode.FULL))

if __name__ == "__main__":
    gateway.run()
