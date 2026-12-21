"""
Level 6 · Cascade routing: rules first, a model next, a fallback last
=====================================================================

Chain routing strategies into tiers. Each tier picks an agent or abstains,
and the next tier gets its turn: deterministic rules always win, a model
handles the rest, and the fallback makes sure someone always answers.

What you learn:
- CascadeRoutingStrategy: tries its tiers in order. A tier that fails or
  abstains (returns None) falls through to the next one.
- LogicRoutingStrategy first: hard rules (a lost card, a request for a human)
  that must never depend on a model. The selector returns None when no rule
  matches.
- DecisionModelRoutingStrategy next, with SystemOneDecisionAdapter: one
  fast call to a typed decision model returns calibrated probabilities. It
  stays with the active agent when the message continues its flow, switches
  only above switch_threshold, escalates to a human when the user is
  frustrated, and abstains when unsure or on any error.
  SystemOneDecisionAdapter.typesafe() calls TypeSafe Jev and
  SystemOneDecisionAdapter.perplexity() calls Perplexity Decider.
- LLMIntentRoutingStrategy in its place when no decision model is configured.
- FallbackRoutingStrategy last: the active agent, else a default agent.
- The "route" event shows which tier decided (signals["cascade_tier"],
  counted from 0).

Requires:
- OPENAI_API_KEY
- Optional: TYPESAFE_API_KEY or PERPLEXITY_API_KEY to route with a decision
  model, plus httpx (`poetry install --with dev` or `pip install httpx`).
  Without them, the second tier is LLMIntentRoutingStrategy.

Run from the repository root:
    poetry run python examples/06_rag_and_routing/06_cascade_router.py

Try: "what are your opening hours?", "send 50 dollars to Ana", "yes",
"I lost my card", "this is useless, I want a human". /route shows the active
agent, /reset all starts over.
"""
import os
import re
import sys

from dotenv import load_dotenv
from loguru import logger as log

from cel import (
    CascadeRoutingStrategy,
    DecisionModelRoutingStrategy,
    FallbackRoutingStrategy,
    FunctionContext,
    LLMIntentRoutingStrategy,
    LogicRoutingStrategy,
    MacawAssistant,
    MessageGateway,
    Param,
    PromptTemplate,
    RouterAssistant,
    StreamMode,
)
from cel.assistants.router import SystemOneDecisionAdapter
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


general_agent = build_agent(
    "General Agent", "Answers general questions about Cel Bank: hours, branches, fees",
    "You are the general assistant of Cel Bank. Branches open 9am to 5pm, Monday to Friday.",
)
transfer_agent = build_agent(
    "Transfer Agent", "Sends money to other people",
    "You are the transfers assistant of Cel Bank. Collect the amount and the recipient, "
    "confirm them with the customer, then call send_money.",
)
cards_agent = build_agent(
    "Cards Agent", "Blocks lost or stolen cards",
    "You are the cards assistant of Cel Bank. Ask for the last 4 digits of the card, then call block_card.",
)
human_agent = build_agent(
    "Human Agent", "Hands the conversation to a person",
    "Apologize for the trouble and tell the customer a person from Cel Bank will reply "
    "in this chat within 10 minutes.",
)


@transfer_agent.function("send_money", "Send money once the customer confirmed amount and recipient", params=[
    Param("amount", "number", "Amount in US dollars", required=True),
    Param("recipient", "string", "Name of the person who receives the money", required=True),
])
async def send_money(params: dict):
    # Demo only: no money moves.
    return FunctionContext.response_text(f"Transfer of {params['amount']} USD to {params['recipient']} completed.")


@cards_agent.function("block_card", "Block the customer's card", params=[
    Param("last_digits", "string", "Last 4 digits of the card", required=True),
])
async def block_card(params: dict):
    # Demo only: no card is blocked.
    return FunctionContext.response_text(f"Card ending in {params['last_digits']} is blocked.")


def hard_rules(text: str):
    words = set(re.findall(r"[a-z]+", text.lower()))
    if words & {"lost", "stolen"}:
        return cards_agent
    if "human" in words:
        return human_agent
    return None


def model_tier():
    # Both adapters read their API key from the environment. Pin a model
    # version when you tune the thresholds against it.
    if os.getenv("TYPESAFE_API_KEY"):
        adapter = SystemOneDecisionAdapter.typesafe("jev-1.16.0")
    elif os.getenv("PERPLEXITY_API_KEY"):
        adapter = SystemOneDecisionAdapter.perplexity("pplx-decider-v1.3")
    else:
        # Without default_assistant it abstains when unsure, so the next tier decides.
        return LLMIntentRoutingStrategy(model="gpt-4o-mini")
    return DecisionModelRoutingStrategy(
        adapter=adapter,
        switch_threshold=0.80,
        continuation_threshold=0.70,
        frustration_threshold=0.70,
        human_escalation_handler=human_agent,
        timeout=2.0,
    )


router = RouterAssistant(
    assistants=[general_agent, transfer_agent, cards_agent, human_agent],
    strategy=CascadeRoutingStrategy([
        LogicRoutingStrategy(hard_rules, reason="hard_rule"),
        model_tier(),
        FallbackRoutingStrategy(general_agent),
    ]),
    # Used if the whole cascade fails.
    fallback_assistant=general_agent,
    history_store=history_store,
    state_store=state_store,
)


@router.event("route")
async def on_route(data: dict):
    signals = data["signals"] or {}
    print(f"   [route] tier {signals.get('cascade_tier')} ({signals.get('strategy')}) -> "
          f"{data['assistant']} ({data['reason']}, confidence={data['confidence']})")


gateway = MessageGateway(assistant=router, host="127.0.0.1", port=5004)
gateway.register_connector(CliConnector(stream_mode=StreamMode.FULL))

if __name__ == "__main__":
    gateway.run()
