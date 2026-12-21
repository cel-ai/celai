"""
Level 6 · Routing between agents with your own logic
====================================================

Split a large assistant into small agents with focused prompts and tools, and
pick the agent for each message with a plain Python function. The function
decides from the conversation state, so routing is deterministic and free.

What you learn:
- RouterAssistant: an assistant made of other assistants. The gateway sees a
  single assistant.
- LogicRoutingStrategy: wraps your selector function. It receives any of
  lead, session_id, text, message, state, assistants and active_agent by
  name, and returns the agent for this message.
- Shared history and state: every agent sees the whole conversation, and a
  tool in one agent (register_customer) changes where the next message goes.
- Building each agent in its own module (onboarding_agent.py,
  balance_agent.py).

The next examples pick the agent with an LLM (04_agentic_router.py), let the
agents hand off to each other (05_sticky_handoff.py), and chain strategies
(06_cascade_router.py).

Requires:
- OPENAI_API_KEY

Run from the repository root:
    poetry run python examples/06_rag_and_routing/03_logic_router/assistant.py

Ask for your balance: the onboarding agent registers you first, then the
balance agent answers. /state shows the routing flag, /route shows the
active agent, /reset all starts over.
"""
import sys

from dotenv import load_dotenv
from loguru import logger as log

from cel import BaseAssistant, LogicRoutingStrategy, MessageGateway, RouterAssistant, StreamMode
from cel.connectors import CliConnector
from cel.stores import InMemoryHistoryProvider, InMemoryStateProvider

from balance_agent import build_balance_agent
from onboarding_agent import build_onboarding_agent

load_dotenv()

# Keep errors only, so the chat stays readable. Cel.ai reports assistants
# without a "message" event handler as an error; this one has none on purpose.
log.remove()
log.add(sys.stderr, level="ERROR", filter=lambda record: record["message"] != "Event message not found")

# The router requires all its agents to use the same stores. Create them once
# and pass them to every agent and to the router.
history_store = InMemoryHistoryProvider()
state_store = InMemoryStateProvider()

onboarding_agent = build_onboarding_agent(history_store, state_store)
balance_agent = build_balance_agent(history_store, state_store)


def select_agent(state: dict) -> BaseAssistant:
    # Read the state here, don't write it: change it from the agents' tools.
    if state.get("is_registered"):
        return balance_agent
    return onboarding_agent


router = RouterAssistant(
    assistants=[onboarding_agent, balance_agent],
    strategy=LogicRoutingStrategy(select_agent),
    history_store=history_store,
    state_store=state_store,
)

gateway = MessageGateway(assistant=router, host="127.0.0.1", port=5004)
gateway.register_connector(CliConnector(stream_mode=StreamMode.FULL))

if __name__ == "__main__":
    gateway.run()
