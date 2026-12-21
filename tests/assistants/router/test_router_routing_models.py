from dataclasses import dataclass

import pytest

from cel.assistants.router.routing import (
    ACTIVE_AGENT_KEY,
    FLOW_LOCK_KEY,
    HANDOFF_REQUEST_KEY,
    RouteDecision,
    RoutingContext,
    RoutingStrategy,
    build_context_window,
    find_assistant,
    format_context_window,
    history_entry_to_turn,
    request_handoff,
)
from cel.stores.state.state_inmemory_provider import InMemoryStateProvider
from tests.assistants.router.support import FakeAssistant, FakeLead, lc_entry


def test_route_decision_defaults():
    agent = FakeAssistant("A")
    decision = RouteDecision(assistant=agent)
    assert decision.confidence is None and decision.reason is None and decision.signals is None


@pytest.mark.parametrize("confidence", [-0.1, 1.01])
def test_route_decision_rejects_confidence_out_of_range(confidence):
    with pytest.raises(ValueError):
        RouteDecision(assistant=FakeAssistant("A"), confidence=confidence)


def test_routing_context_exposes_session_id():
    ctx = RoutingContext(lead=FakeLead("abc"), text="hi", raw_message=None, state={}, history=[], assistants=[])
    assert ctx.session_id == "abc"
    assert ctx.active_agent is None and ctx.flow_lock is None and ctx.context_window is None


def test_routing_strategy_protocol_is_runtime_checkable():
    class Strategy:
        async def select(self, ctx):
            return None

    assert isinstance(Strategy(), RoutingStrategy)
    assert not isinstance(object(), RoutingStrategy)


@pytest.mark.parametrize("name", [
    "Balance Agent", " balance agent\n", '"Balance Agent".', "BALANCE AGENT!", "`Balance Agent`",
])
def test_find_assistant_normalizes_names(name):
    balance = FakeAssistant("Balance Agent")
    assert find_assistant(name, [FakeAssistant("Transfer Agent"), balance]) is balance


@pytest.mark.parametrize("name", [None, "", "...", "Unknown"])
def test_find_assistant_returns_none_when_not_found(name):
    assert find_assistant(name, [FakeAssistant("Balance Agent")]) is None


def test_find_assistant_prefers_exact_match_and_skips_unnamed():
    unnamed = FakeAssistant(None)
    exact = FakeAssistant("agent")
    other = FakeAssistant("Agent")
    assert find_assistant("Agent", [unnamed, exact, other]) is other
    assert find_assistant("AGENT", [unnamed, exact, other]) is exact


@dataclass
class _Msg:
    type: str
    content: object
    additional_kwargs: dict = None


@pytest.mark.parametrize("entry, expected", [
    (lc_entry("human", "hello"), {"role": "user", "text": "hello", "agent": None}),
    (lc_entry("ai", "hi there"), {"role": "assistant", "text": "hi there", "agent": None}),
    ({"role": "assistant", "content": "plain", "metadata": {"agent": "A"}},
     {"role": "assistant", "text": "plain", "agent": "A"}),
    ({"lc": 1, "type": "constructor", "id": ["x", "HumanMessage"], "kwargs": {"content": "no type"}},
     {"role": "user", "text": "no type", "agent": None}),
    (_Msg("human", [{"type": "text", "text": "multi"}, "part"]), {"role": "user", "text": "multi part", "agent": None}),
    (_Msg("ai", "tagged", {"agent": "Payments"}), {"role": "assistant", "text": "tagged", "agent": "Payments"}),
])
def test_history_entry_to_turn(entry, expected):
    assert history_entry_to_turn(entry) == expected


@pytest.mark.parametrize("entry", [lc_entry("tool", "result"), lc_entry("ai", "   "), {"content": "no role"}, {}])
def test_history_entry_to_turn_skips_tools_and_empty_entries(entry):
    assert history_entry_to_turn(entry) is None


def test_history_entry_to_turn_truncates():
    assert history_entry_to_turn(lc_entry("human", "x" * 500), max_chars=10)["text"] == "x" * 10


def test_build_context_window_keeps_last_turns_current_text_and_state():
    history = [lc_entry("human" if i % 2 == 0 else "ai", f"m{i}") for i in range(10)]
    history.insert(5, lc_entry("tool", "ignored"))
    state = {ACTIVE_AGENT_KEY: "Payments", FLOW_LOCK_KEY: "payment_confirmation", "other": 1}

    window = build_context_window(history, state, n_turns=2, text="200")

    assert [w["text"] for w in window[:-2]] == ["m6", "m7", "m8", "m9"]
    assert window[-2] == {"role": "user", "text": "200", "agent": None}
    assert window[-1] == {"active_agent": "Payments", "flow_lock": "payment_confirmation"}


def test_build_context_window_handles_empty_inputs():
    assert build_context_window([], {}) == [{"active_agent": None, "flow_lock": None}]
    assert build_context_window(None, None, n_turns=0, text="hi") == [
        {"role": "user", "text": "hi", "agent": None},
        {"active_agent": None, "flow_lock": None},
    ]


def test_format_context_window_renders_dialog_lines_only():
    window = [
        {"role": "assistant", "text": "How much?", "agent": "Payments"},
        {"role": "user", "text": "200", "agent": None},
        {"active_agent": "Payments", "flow_lock": None},
    ]
    assert format_context_window(window) == "assistant (Payments): How much?\nuser: 200"
    assert format_context_window(None) == ""


@pytest.mark.asyncio
async def test_request_handoff_writes_the_request():
    store = InMemoryStateProvider()
    await request_handoff(store, "s1", "Balance Agent", reason="balance question")
    assert await store.get_key_value("s1", HANDOFF_REQUEST_KEY) == {"assistant": "Balance Agent", "reason": "balance question"}
