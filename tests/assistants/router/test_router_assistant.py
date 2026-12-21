import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from cel.assistants.common import EventResponse
from cel.assistants.router.cascade_strategy import CascadeRoutingStrategy
from cel.assistants.router.logic_strategy import LogicRoutingStrategy
from cel.assistants.router.router_assistant import RouterAssistant
from cel.assistants.router.routing import (
    ACTIVE_AGENT_KEY,
    FLOW_LOCK_KEY,
    FLOW_STATE_KEY,
    HANDOFF_CONTEXT_KEY,
    HANDOFF_REQUEST_KEY,
    LAST_TURN_AT_KEY,
    NoRouteError,
    RouteDecision,
    request_handoff,
)
from cel.assistants.router.sticky_strategy import StickyAgentStrategy
from cel.prompt.prompt_template import PromptTemplate
from cel.stores.history.history_inmemory_provider import InMemoryHistoryProvider
from cel.stores.state.state_inmemory_provider import InMemoryStateProvider
from tests.assistants.router.support import FakeAssistant, FakeLead, collect, lc_entry, message


class Recorder:
    """Strategy that records contexts and replays queued decisions (or a callable)."""

    def __init__(self, *decisions):
        self.decisions = list(decisions)
        self.contexts = []

    async def select(self, ctx):
        self.contexts.append(ctx)
        decision = self.decisions.pop(0) if len(self.decisions) > 1 else self.decisions[0]
        if isinstance(decision, Exception):
            raise decision
        return decision(ctx) if callable(decision) else decision


@pytest.fixture
def stores():
    return InMemoryHistoryProvider(), InMemoryStateProvider()


@pytest.fixture
def agents():
    return FakeAssistant("Payments", "Sends money"), FakeAssistant("Balance", "Answers balances")


def make_router(agents, strategy, stores=None, **kwargs):
    history, state = stores or (None, None)
    return RouterAssistant(list(agents), strategy, history_store=history, state_store=state, **kwargs)


async def state_of(router, session="session-1"):
    return await router._state_store.get_store(session) or {}


# --- construction ------------------------------------------------------------------

def test_requires_assistants(agents):
    with pytest.raises(ValueError):
        RouterAssistant([], lambda: None)
    with pytest.raises(TypeError):
        RouterAssistant([object()], lambda: None)


def test_validates_fallback_and_min_confidence(agents):
    with pytest.raises(ValueError):
        make_router(agents, lambda: None, fallback_assistant=FakeAssistant("Outsider"))
    with pytest.raises(ValueError):
        make_router(agents, lambda: None, min_confidence=1.5)


def test_rejects_invalid_strategy(agents):
    with pytest.raises(TypeError):
        make_router(agents, 42)


def test_wraps_selector_functions_in_logic_strategy(agents):
    router = make_router(agents, lambda state: agents[0])
    assert isinstance(router.strategy, LogicRoutingStrategy)
    assert router.assistants == list(agents) and router.assistants is not router._assistants


def test_children_share_the_router_stores(agents, stores):
    router = make_router(agents, lambda: agents[0], stores)
    for agent in agents:
        assert agent._history_store is router._history_store is stores[0]
        assert agent._state_store is router._state_store is stores[1]


def test_duplicate_names_are_allowed(stores):
    router = RouterAssistant([FakeAssistant("Macaw"), FakeAssistant("Macaw")], lambda assistants: assistants[1])
    assert len(router.assistants) == 2


# --- routing and streaming ------------------------------------------------------------

@pytest.mark.asyncio
async def test_new_message_streams_selected_assistant_chunks(agents, stores):
    payments, balance = agents
    router = make_router(agents, Recorder(RouteDecision(balance, confidence=0.9, reason="test")), stores)

    chunks = await collect(router.new_message(message("my balance?")))

    assert "".join(c.content for c in chunks) == "Hello from Balance."
    assert len(chunks) > 1 and chunks[-1].is_partial is False
    assert balance.calls == [("new_message", "my balance?")] and payments.calls == []


@pytest.mark.asyncio
async def test_streaming_is_not_buffered(stores):
    release = asyncio.Event()

    class Slow(FakeAssistant):
        async def new_message(self, message, local_state={}):
            from cel.assistants.stream_content_chunk import StreamContentChunk
            yield StreamContentChunk(content="first", is_partial=True)
            await release.wait()
            yield StreamContentChunk(content="second", is_partial=False)

    slow = Slow("Slow")
    router = make_router([slow], lambda: slow, stores)
    stream = router.new_message(message("hi"))
    first = await asyncio.wait_for(stream.__anext__(), timeout=1)
    assert first.content == "first"
    release.set()
    assert [c.content async for c in stream] == ["second"]


@pytest.mark.asyncio
async def test_routing_context_is_built_from_state_and_history(agents, stores):
    payments, balance = agents
    history, state = stores
    await history.append_to_history("session-1", lc_entry("ai", "How much do you want to pay?"))
    await state.set_store("session-1", {ACTIVE_AGENT_KEY: "Payments", FLOW_LOCK_KEY: "payment_confirmation",
                                        LAST_TURN_AT_KEY: "2026-12-21T06:00:00+00:00", "user": "Ana"})
    strategy = Recorder(RouteDecision(payments))
    router = make_router(agents, strategy, stores)

    await collect(router.new_message(message("200")))

    ctx = strategy.contexts[0]
    assert ctx.text == "200" and ctx.raw_message.text == "200"
    assert ctx.active_agent is payments and ctx.flow_lock == "payment_confirmation"
    assert ctx.last_turn_at == datetime(2026, 12, 21, 6, tzinfo=timezone.utc)
    assert ctx.state["user"] == "Ana" and ctx.assistants == [payments, balance]
    assert ctx.context_window == [
        {"role": "assistant", "text": "How much do you want to pay?", "agent": None},
        {"role": "user", "text": "200", "agent": None},
        {"active_agent": "Payments", "flow_lock": "payment_confirmation"},
    ]


@pytest.mark.asyncio
async def test_routing_state_is_persisted_after_the_turn(agents, stores):
    payments, balance = agents
    router = make_router(agents, Recorder(RouteDecision(balance)), stores)
    before = datetime.now(timezone.utc)

    await collect(router.new_message(message("hi")))

    state = await state_of(router)
    assert state[ACTIVE_AGENT_KEY] == "Balance"
    assert before <= datetime.fromisoformat(state[LAST_TURN_AT_KEY]) <= datetime.now(timezone.utc)


@pytest.mark.asyncio
async def test_route_and_get_assistant_do_not_change_state(agents, stores):
    payments, balance = agents
    router = make_router(agents, Recorder(RouteDecision(balance)), stores)
    lead = FakeLead()
    assert (await router.route(lead, "hi")).assistant is balance
    assert await router.get_assistant(lead, "hi") is balance
    assert await router.get_assistant(lead, message("hi", lead)) is balance
    assert await state_of(router) == {}


@pytest.mark.asyncio
async def test_blend_uses_the_selected_assistant(agents, stores):
    payments, balance = agents
    router = make_router(agents, Recorder(RouteDecision(payments)), stores)
    assert await router.blend(FakeLead(), "remind about payment", 3) == "Payments: remind about payment"
    assert payments.calls == [("blend", "remind about payment")]
    assert await state_of(router) == {}


# --- validation and fallback -------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("outcome, cause", [
    (None, "abstained"),
    (RuntimeError("boom"), "error:RuntimeError"),
    ("not a decision", "invalid_decision:str"),
    (lambda ctx: RouteDecision(FakeAssistant("Outsider")), "unknown_assistant"),
    (lambda ctx: RouteDecision(ctx.assistants[1], confidence=0.2), "low_confidence"),
])
async def test_falls_back_when_the_decision_cannot_be_used(agents, stores, outcome, cause):
    payments, balance = agents
    router = make_router(agents, Recorder(outcome), stores, fallback_assistant=payments, min_confidence=0.5)

    decision = await router.route(FakeLead(), "hi")

    assert decision.assistant is payments
    assert decision.reason == f"fallback:{cause}"
    assert decision.signals["fallback_cause"] == cause


@pytest.mark.asyncio
async def test_fallback_signals_describe_the_rejected_decision(agents, stores):
    payments, balance = agents
    router = make_router(agents, Recorder(RouteDecision(balance, confidence=0.3)), stores,
                         fallback_assistant=payments, min_confidence=0.6)
    decision = await router.route(FakeLead(), "hi")
    assert decision.signals == {"fallback_cause": "low_confidence", "rejected_assistant": "Balance",
                                "rejected_confidence": 0.3}

    router = make_router(agents, Recorder(ValueError("bad")), stores, fallback_assistant=payments)
    assert (await router.route(FakeLead(), "hi")).signals["error"] == "ValueError: bad"


@pytest.mark.asyncio
async def test_without_fallback_failures_raise_no_route_error(agents, stores):
    router = make_router(agents, Recorder(RuntimeError("boom")), stores)
    with pytest.raises(NoRouteError) as info:
        await collect(router.new_message(message("hi")))
    assert isinstance(info.value.__cause__, RuntimeError)

    router = make_router(agents, Recorder(None), stores)
    with pytest.raises(NoRouteError):
        await router.route(FakeLead(), "hi")


@pytest.mark.asyncio
async def test_low_confidence_without_fallback_keeps_the_decision(agents, stores):
    decision = RouteDecision(agents[1], confidence=0.1)
    router = make_router(agents, Recorder(decision), stores, min_confidence=0.5)
    assert await router.route(FakeLead(), "hi") is decision


@pytest.mark.asyncio
async def test_cascade_without_decision_uses_router_fallback(agents, stores):
    router = make_router(agents, CascadeRoutingStrategy([Recorder(None)]), stores, fallback_assistant=agents[1])
    decision = await router.route(FakeLead(), "hi")
    assert decision.assistant is agents[1] and decision.reason == "fallback:error:NoRouteError"


@pytest.mark.asyncio
async def test_sync_strategy_select_is_supported(agents, stores):
    class SyncStrategy:
        def select(self, ctx):
            return RouteDecision(ctx.assistants[1])

    router = make_router(agents, SyncStrategy(), stores)
    assert (await router.route(FakeLead(), "hi")).assistant is agents[1]


# --- events --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_message_event_of_selected_assistant_is_forwarded(agents, stores):
    payments, balance = agents
    seen = []

    @balance.event("message")
    async def on_message(message):
        seen.append(message.text)

    router = make_router(agents, lambda: balance, stores)
    await collect(router.new_message(message("hi")))
    assert seen == ["hi"] and balance.calls == [("new_message", "hi")]


@pytest.mark.asyncio
async def test_message_event_can_disable_the_ai_response(agents, stores):
    payments, balance = agents

    @balance.event("message")
    def on_message():
        return EventResponse(disable_ai_response=True)

    router = make_router(agents, lambda: balance, stores)
    assert await collect(router.new_message(message("hi"))) == []
    assert balance.calls == []
    assert (await state_of(router))[ACTIVE_AGENT_KEY] == "Balance"


@pytest.mark.asyncio
async def test_message_event_forwarding_can_be_disabled(agents, stores):
    payments, balance = agents

    @balance.event("message")
    def on_message():
        raise AssertionError("must not fire")

    router = make_router(agents, lambda: balance, stores, forward_message_events=False)
    assert await collect(router.new_message(message("hi")))


@pytest.mark.asyncio
async def test_route_event_reports_every_decision(agents, stores):
    payments, balance = agents
    events = []
    router = make_router(agents, Recorder(RouteDecision(balance, 0.8, "why", {"s": 1})), stores)

    @router.event(RouterAssistant.ROUTE_EVENT)
    async def on_route(data, lead):
        events.append((data, lead.get_session_id()))

    await collect(router.new_message(message("hi")))
    assert events == [({"assistant": "Balance", "confidence": 0.8, "reason": "why", "signals": {"s": 1},
                        "previous_agent": None}, "session-1")]


@pytest.mark.asyncio
async def test_failing_route_event_does_not_break_the_turn(agents, stores):
    router = make_router(agents, lambda: agents[0], stores)

    @router.event(RouterAssistant.ROUTE_EVENT)
    def on_route():
        raise RuntimeError("observer bug")

    assert await collect(router.new_message(message("hi")))


# --- handoffs ------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_switching_away_from_a_locked_flow_parks_it(agents, stores):
    payments, balance = agents
    await stores[1].set_store("session-1", {ACTIVE_AGENT_KEY: "Payments", FLOW_LOCK_KEY: "payment_confirmation",
                                            FLOW_STATE_KEY: {"amount": 200, "recipient": "Maria"}})
    seen_by_balance = {}

    async def on_turn(agent, msg):
        seen_by_balance.update(await agent._state_store.get_store("session-1"))

    balance.on_turn = on_turn
    router = make_router(agents, Recorder(RouteDecision(balance, reason="user_requested_balance")), stores)
    await collect(router.new_message(message("what is my balance?")))

    assert seen_by_balance[ACTIVE_AGENT_KEY] == "Balance"
    assert seen_by_balance[HANDOFF_CONTEXT_KEY] == {
        "from_agent": "Payments", "to_agent": "Balance", "parked_flow": "payment_confirmation",
        "parked_state": {"amount": 200, "recipient": "Maria"}, "reason": "user_requested_balance",
    }
    assert seen_by_balance[FLOW_LOCK_KEY] is None and seen_by_balance[FLOW_STATE_KEY] is None


@pytest.mark.asyncio
async def test_parking_can_be_disabled(agents, stores):
    payments, balance = agents
    await stores[1].set_store("session-1", {ACTIVE_AGENT_KEY: "Payments", FLOW_LOCK_KEY: "payment_confirmation"})
    router = make_router(agents, lambda: balance, stores, park_locked_flows=False)
    await collect(router.new_message(message("balance?")))
    state = await state_of(router)
    assert state[FLOW_LOCK_KEY] == "payment_confirmation" and HANDOFF_CONTEXT_KEY not in state


@pytest.mark.asyncio
async def test_staying_on_the_active_agent_keeps_the_flow_lock(agents, stores):
    payments, balance = agents
    await stores[1].set_store("session-1", {ACTIVE_AGENT_KEY: "Payments", FLOW_LOCK_KEY: "payment_confirmation"})
    router = make_router(agents, lambda active_agent: active_agent, stores)
    await collect(router.new_message(message("200")))
    state = await state_of(router)
    assert state[FLOW_LOCK_KEY] == "payment_confirmation" and HANDOFF_CONTEXT_KEY not in state


@pytest.mark.asyncio
async def test_tool_requested_handoff_takes_effect_on_the_next_message(agents, stores):
    payments, balance = agents

    async def hand_off(agent, msg):
        await request_handoff(agent._state_store, msg.lead.get_session_id(), "Balance", "balance question")

    payments.on_turn = hand_off
    router = make_router(agents, StickyAgentStrategy(initial=LogicRoutingStrategy(lambda: payments)), stores)

    await collect(router.new_message(message("send money, then show my balance")))
    state = await state_of(router)
    assert state[ACTIVE_AGENT_KEY] == "Payments"
    assert state[HANDOFF_REQUEST_KEY] == {"assistant": "Balance", "reason": "balance question"}

    payments.on_turn = None
    await collect(router.new_message(message("ok")))
    state = await state_of(router)
    assert state[ACTIVE_AGENT_KEY] == "Balance" and state[HANDOFF_REQUEST_KEY] is None
    assert balance.calls == [("new_message", "ok")]

    await collect(router.new_message(message("thanks")))
    assert balance.calls[-1] == ("new_message", "thanks")


@pytest.mark.asyncio
async def test_handoff_tool_registers_a_transfer_function(agents, stores):
    payments, balance = agents
    router = make_router(agents, StickyAgentStrategy(initial=LogicRoutingStrategy(lambda: payments)), stores)
    router.add_handoff_tool()

    definition = payments.function_handlers["request_transfer"]["definition"]
    assert definition.parameters[0].enum == ["Balance"]
    lead = FakeLead()
    response = await payments.call_function("request_transfer", {"assistant": "Balance", "reason": "r"}, lead)
    assert "Balance" in response.text
    assert await stores[1].get_key_value("session-1", HANDOFF_REQUEST_KEY) == {"assistant": "Balance", "reason": "r"}

    response = await payments.call_function("request_transfer", {"assistant": "Ghost"}, lead)
    assert "Unknown assistant" in response.text


def test_handoff_tool_is_skipped_with_a_single_assistant(stores):
    only = FakeAssistant("Only")
    RouterAssistant([only], lambda: only).add_handoff_tool()
    assert only.function_handlers == {}


@pytest.mark.asyncio
async def test_session_timeout_forgets_the_active_agent_and_flow_lock(agents, stores):
    payments, balance = agents
    stale = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    await stores[1].set_store("session-1", {ACTIVE_AGENT_KEY: "Payments", FLOW_LOCK_KEY: "payment",
                                            LAST_TURN_AT_KEY: stale})
    strategy = Recorder(lambda ctx: RouteDecision(ctx.active_agent or balance))
    router = make_router(agents, strategy, stores, session_timeout=3600)

    await collect(router.new_message(message("hello again")))

    ctx = strategy.contexts[0]
    assert ctx.active_agent is None and ctx.flow_lock is None
    assert ctx.context_window[-1] == {"active_agent": None, "flow_lock": None}
    state = await state_of(router)
    assert state[ACTIVE_AGENT_KEY] == "Balance" and state[FLOW_LOCK_KEY] is None
    assert HANDOFF_CONTEXT_KEY not in state


@pytest.mark.asyncio
async def test_recent_session_keeps_the_active_agent(agents, stores):
    recent = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    await stores[1].set_store("session-1", {ACTIVE_AGENT_KEY: "Payments", LAST_TURN_AT_KEY: recent})
    strategy = Recorder(lambda ctx: RouteDecision(ctx.active_agent))
    router = make_router(agents, strategy, stores, session_timeout=3600)
    await collect(router.new_message(message("hi")))
    assert strategy.contexts[0].active_agent is agents[0]


@pytest.mark.asyncio
async def test_unparseable_last_turn_at_is_ignored(agents, stores):
    await stores[1].set_store("session-1", {ACTIVE_AGENT_KEY: "Payments", LAST_TURN_AT_KEY: "yesterday"})
    strategy = Recorder(lambda ctx: RouteDecision(ctx.active_agent))
    router = make_router(agents, strategy, stores, session_timeout=60)
    await collect(router.new_message(message("hi")))
    assert strategy.contexts[0].active_agent is agents[0] and strategy.contexts[0].last_turn_at is None


@pytest.mark.asyncio
async def test_stateless_routing_writes_nothing(agents, stores):
    router = make_router(agents, lambda: agents[1], stores, track_routing_state=False)
    await request_handoff(stores[1], "session-1", "Payments")
    await collect(router.new_message(message("hi")))
    assert await state_of(router) == {HANDOFF_REQUEST_KEY: {"assistant": "Payments", "reason": None}}


# --- client commands -------------------------------------------------------------------

async def run_command(router, command, *args):
    return await collect(router.process_client_command(FakeLead(), command, list(args)))


@pytest.mark.asyncio
async def test_reset_clears_history_and_optionally_state(agents, stores):
    history, state = stores
    router = make_router(agents, lambda: agents[0], stores)
    await history.append_to_history("session-1", lc_entry("human", "hi"))
    await state.set_key_value("session-1", "k", "v")

    assert await run_command(router, "reset") == ["History cleared"]
    assert await history.get_history("session-1") == [] and await state_of(router) == {"k": "v"}
    assert await run_command(router, "reset", "all") == ["History cleared", "State cleared"]
    assert await state_of(router) == {}


@pytest.mark.asyncio
async def test_state_command(agents, stores):
    router = make_router(agents, lambda: agents[0], stores)
    assert await run_command(router, "state") == ["No state found"]
    await stores[1].set_store("session-1", {"a": 1, "b": "x"})
    assert await run_command(router, "state") == ["a: 1", "b: x"]


@pytest.mark.asyncio
async def test_history_command(agents, stores):
    router = make_router(agents, lambda: agents[0], stores)
    assert await run_command(router, "history") == ["History is empty"]
    await stores[0].append_to_history("session-1", lc_entry("human", "hola ñandú"))
    [line] = await run_command(router, "history")
    assert json.loads(line) == lc_entry("human", "hola ñandú") and "ñandú" in line


@pytest.mark.asyncio
async def test_set_command_works_without_existing_state(agents, stores):
    router = make_router(agents, lambda: agents[0], stores)
    assert await run_command(router, "set", "plan") == ["Not enough arguments"]
    assert await run_command(router, "set", "plan", "gold") == ["State updated: plan: gold"]
    assert await run_command(router, "set", "name", "Ana", "Maria") == ["State updated: name: Ana Maria"]
    assert await state_of(router) == {"plan": "gold", "name": "Ana Maria"}


@pytest.mark.asyncio
async def test_prompt_command_reads_the_prompt_template_text(stores):
    long_prompt = "You are the payments assistant. " * 20
    payments = FakeAssistant("Payments", prompt=PromptTemplate(long_prompt))
    balance = FakeAssistant("Balance", prompt=PromptTemplate("You answer balances."))
    router = make_router([payments, balance], lambda: payments, stores)

    lines = await run_command(router, "prompt")
    assert lines == ["Router Assistant (LogicRoutingStrategy) -> Payments", long_prompt[:250]]
    lines = await run_command(router, "prompt", "all")
    assert "".join(lines[1:]) == long_prompt and all(len(line) <= 250 for line in lines[1:])

    await stores[1].set_key_value("session-1", ACTIVE_AGENT_KEY, "Balance")
    assert (await run_command(router, "prompt"))[1] == "You answer balances."


@pytest.mark.asyncio
async def test_prompt_command_with_empty_prompt(agents, stores):
    router = make_router(agents, lambda: agents[0], stores, fallback_assistant=agents[1])
    assert await run_command(router, "prompt") == ["Router Assistant (LogicRoutingStrategy) -> Balance", "Prompt is empty"]


@pytest.mark.asyncio
async def test_route_command(agents, stores):
    router = make_router(agents, lambda: agents[0], stores)
    await stores[1].set_store("session-1", {ACTIVE_AGENT_KEY: "Balance", FLOW_LOCK_KEY: "x"})
    assert await run_command(router, "route") == [
        "Strategy: LogicRoutingStrategy",
        "- Payments: Sends money",
        "* Balance: Answers balances",
        "flow_lock: x",
        "last_turn_at: None",
    ]


@pytest.mark.asyncio
async def test_unknown_command_yields_nothing(agents, stores):
    assert await run_command(make_router(agents, lambda: agents[0], stores), "unknown") == []


# --- history and insights ----------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("role, lc_type", [("assistant", "ai"), ("user", "human"), ("system", "system")])
async def test_append_message_to_history_uses_langchain_format(agents, stores, role, lc_type):
    router = make_router(agents, lambda: agents[0], stores)
    await router.append_message_to_history(FakeLead(), "text", role=role)
    [entry] = await stores[0].get_history("session-1")
    assert entry["kwargs"]["content"] == "text" and entry["kwargs"]["type"] == lc_type


@pytest.mark.asyncio
async def test_append_message_to_history_rejects_unknown_roles(agents, stores):
    with pytest.raises(ValueError):
        await make_router(agents, lambda: agents[0], stores).append_message_to_history(FakeLead(), "x", role="tool")


@pytest.mark.asyncio
async def test_do_insights_is_not_implemented(agents, stores):
    assert await make_router(agents, lambda: agents[0], stores).do_insights(FakeLead()) == {}
