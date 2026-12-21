"""
Level 6 · Routing between agents with your own logic
====================================================

Split a large assistant into small agents with focused prompts and tools, and
pick the agent for each message with a plain Python function. The function
decides from the conversation state, so routing is deterministic and free.

What you learn:
- LogicRouter: an assistant made of other assistants. The gateway sees a
  single assistant.
- assistant_selector_func: receives any of lead, session_id, message, state
  and assistants by name, and returns the agent for this message.
- Shared history and state: every agent sees the whole conversation, and a
  tool in one agent (register_customer) changes where the next message goes.
- Building each agent in its own module (onboarding_agent.py,
  balance_agent.py).

Requires:
- OPENAI_API_KEY

Run from the repository root:
    poetry run python examples/06_rag_and_routing/03_logic_router/assistant.py

Ask for your balance: the onboarding agent registers you first, then the
balance agent answers. /state shows the routing flag, /reset all starts over.
"""
import sys

from dotenv import load_dotenv
from loguru import logger as log

from cel.assistants.base_assistant import BaseAssistant
from cel.assistants.router.logic_router import LogicRouter
from cel.connectors.cli.cli_connector import CliConnector
from cel.gateway.message_gateway import MessageGateway, StreamMode
from cel.stores.history.history_inmemory_provider import InMemoryHistoryProvider
from cel.stores.state.state_inmemory_provider import InMemoryStateProvider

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


router = LogicRouter(
    assistants=[onboarding_agent, balance_agent],
    assistant_selector_func=select_agent,
    history_store=history_store,
    state_store=state_store,
)

gateway = MessageGateway(assistant=router, host="127.0.0.1", port=5004)
gateway.register_connector(CliConnector(stream_mode=StreamMode.FULL))

if __name__ == "__main__":
    gateway.run()
