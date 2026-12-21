import functools

import pytest

from cel.assistants.router.logic_strategy import LogicRoutingStrategy
from cel.assistants.router.routing import RouteDecision, RoutingContext, RoutingError
from tests.assistants.router.support import FakeAssistant, FakeLead, message

A = FakeAssistant("Onboarding")
B = FakeAssistant("Balance")


def make_ctx(text="hi", raw=True, **overrides):
    lead = FakeLead("s1")
    values = dict(lead=lead, text=text, raw_message=message(text, lead) if raw else None,
                  state={"is_registered": True}, history=[], assistants=[A, B])
    values.update(overrides)
    return RoutingContext(**values)


@pytest.mark.asyncio
async def test_positional_selector_receives_named_arguments():
    seen = {}

    def select(state, lead, session_id, assistants):
        seen.update(state=state, lead=lead, session_id=session_id, assistants=assistants)
        return B if state.get("is_registered") else A

    ctx = make_ctx()
    decision = await LogicRoutingStrategy(select).select(ctx)

    assert decision == RouteDecision(assistant=B, confidence=1.0, reason="logic")
    assert seen == {"state": ctx.state, "lead": ctx.lead, "session_id": "s1", "assistants": [A, B]}


@pytest.mark.asyncio
async def test_keyword_only_selector_receives_arguments():
    def select(*, state, lead):
        assert lead.get_session_id() == "s1"
        return B if state["is_registered"] else A

    assert (await LogicRoutingStrategy(select).select(make_ctx())).assistant is B


@pytest.mark.asyncio
async def test_async_selector_is_awaited():
    async def select(state):
        return A

    assert (await LogicRoutingStrategy(select).select(make_ctx())).assistant is A


@pytest.mark.asyncio
async def test_message_is_the_raw_message_and_text_is_a_string():
    captured = {}

    def select(message, text, raw_message):
        captured.update(message=message, text=text, raw_message=raw_message)
        return A

    ctx = make_ctx("hello")
    await LogicRoutingStrategy(select).select(ctx)
    assert captured["message"] is ctx.raw_message
    assert captured["text"] == "hello"
    assert captured["raw_message"].text == "hello"


@pytest.mark.asyncio
async def test_message_falls_back_to_text_without_raw_message():
    captured = {}

    def select(message):
        captured["message"] = message
        return A

    await LogicRoutingStrategy(select).select(make_ctx("blend text", raw=False))
    assert captured["message"] == "blend text"


@pytest.mark.asyncio
async def test_var_kwargs_selector_receives_everything():
    captured = {}

    def select(**kwargs):
        captured.update(kwargs)
        return A

    await LogicRoutingStrategy(select).select(make_ctx(flow_lock="payment"))
    assert set(captured) >= {"ctx", "lead", "session_id", "message", "text", "state", "history", "assistants",
                             "active_agent", "flow_lock", "last_turn_at", "context_window"}
    assert captured["flow_lock"] == "payment"


@pytest.mark.asyncio
async def test_selector_with_optional_unknown_parameter_and_partial():
    def select(state, unknown="default"):
        return A if unknown == "default" else B

    assert (await LogicRoutingStrategy(select).select(make_ctx())).assistant is A
    partial = functools.partial(lambda target, state: target, B)
    assert (await LogicRoutingStrategy(partial).select(make_ctx())).assistant is B


@pytest.mark.asyncio
async def test_callable_object_selector():
    class Selector:
        def __call__(self, active_agent):
            return active_agent or A

    assert (await LogicRoutingStrategy(Selector()).select(make_ctx(active_agent=B))).assistant is B


@pytest.mark.asyncio
async def test_hold_rule_on_flow_lock():
    def hold(flow_lock, active_agent):
        return active_agent if flow_lock else None

    strategy = LogicRoutingStrategy(hold)
    assert (await strategy.select(make_ctx(flow_lock="payment", active_agent=B))).assistant is B
    assert await strategy.select(make_ctx()) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("returned, expected", [("Balance", B), (" balance ", B), (None, None)])
async def test_selector_may_return_names_or_abstain(returned, expected):
    decision = await LogicRoutingStrategy(lambda: returned).select(make_ctx())
    assert (decision.assistant if decision else None) is expected


@pytest.mark.asyncio
async def test_selector_may_return_a_route_decision():
    decision = RouteDecision(assistant=A, confidence=0.4, reason="custom", signals={"x": 1})
    assert await LogicRoutingStrategy(lambda: decision).select(make_ctx()) is decision


@pytest.mark.asyncio
async def test_custom_confidence_and_reason():
    decision = await LogicRoutingStrategy(lambda: A, confidence=None, reason="gate").select(make_ctx())
    assert decision.confidence is None and decision.reason == "gate"


@pytest.mark.asyncio
@pytest.mark.parametrize("returned", [42, object(), "Nobody"])
async def test_invalid_return_values_raise_routing_error(returned):
    with pytest.raises(RoutingError):
        await LogicRoutingStrategy(lambda: returned).select(make_ctx())


def test_selector_must_be_callable():
    with pytest.raises(TypeError):
        LogicRoutingStrategy("not callable")


def test_required_unknown_parameter_fails_fast():
    with pytest.raises(TypeError, match="foo"):
        LogicRoutingStrategy(lambda foo: A)
