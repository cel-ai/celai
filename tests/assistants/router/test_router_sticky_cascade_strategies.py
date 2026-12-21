import pytest

from cel.assistants.router.cascade_strategy import CascadeRoutingStrategy, FallbackRoutingStrategy
from cel.assistants.router.decision_model_strategy import DecisionModelRoutingStrategy
from cel.assistants.router.logic_strategy import LogicRoutingStrategy
from cel.assistants.router.routing import HANDOFF_REQUEST_KEY, NoRouteError, RouteDecision, RoutingContext
from cel.assistants.router.sticky_strategy import StickyAgentStrategy
from tests.assistants.router.support import FakeAssistant, FakeDecisionAdapter, FakeLead, decision_result

PAYMENTS = FakeAssistant("Payments")
BALANCE = FakeAssistant("Balance")
HUMAN = FakeAssistant("Human")
ASSISTANTS = [PAYMENTS, BALANCE, HUMAN]


def make_ctx(state=None, active_agent=None, flow_lock=None, text="hi"):
    return RoutingContext(lead=FakeLead(), text=text, raw_message=None, state=state or {}, history=[],
                          assistants=ASSISTANTS, active_agent=active_agent, flow_lock=flow_lock,
                          context_window=[])


class Fixed:
    def __init__(self, decision=None, error=None):
        self.decision = decision
        self.error = error
        self.calls = 0

    async def select(self, ctx):
        self.calls += 1
        if self.error:
            raise self.error
        return self.decision


class SyncSelect:
    def select(self, ctx):
        return RouteDecision(assistant=BALANCE, reason="sync")


# --- StickyAgentStrategy ------------------------------------------------------

@pytest.mark.asyncio
async def test_sticky_stays_on_active_agent():
    decision = await StickyAgentStrategy(Fixed(RouteDecision(BALANCE))).select(make_ctx(active_agent=PAYMENTS))
    assert decision.assistant is PAYMENTS and decision.reason == "sticky"


@pytest.mark.asyncio
@pytest.mark.parametrize("request_value, reason", [
    ({"assistant": "Balance", "reason": "asked for balance"}, "asked for balance"),
    ("balance", None),
])
async def test_sticky_honors_explicit_handoff(request_value, reason):
    ctx = make_ctx(state={HANDOFF_REQUEST_KEY: request_value}, active_agent=PAYMENTS)
    decision = await StickyAgentStrategy().select(ctx)
    assert decision.assistant is BALANCE and decision.reason == "explicit_handoff"
    assert decision.signals == {"handoff_reason": reason}


@pytest.mark.asyncio
async def test_sticky_ignores_handoff_to_unknown_assistant():
    ctx = make_ctx(state={HANDOFF_REQUEST_KEY: {"assistant": "Ghost"}}, active_agent=PAYMENTS)
    assert (await StickyAgentStrategy().select(ctx)).assistant is PAYMENTS


@pytest.mark.asyncio
async def test_sticky_uses_initial_strategy_without_active_agent():
    initial = Fixed(RouteDecision(BALANCE, reason="initial"))
    assert (await StickyAgentStrategy(initial).select(make_ctx())).reason == "initial"
    assert (await StickyAgentStrategy(SyncSelect()).select(make_ctx())).reason == "sync"
    assert await StickyAgentStrategy().select(make_ctx()) is None


@pytest.mark.asyncio
async def test_sticky_custom_handoff_key():
    ctx = make_ctx(state={"transfer": "Human"}, active_agent=PAYMENTS)
    assert (await StickyAgentStrategy(handoff_key="transfer").select(ctx)).assistant is HUMAN


# --- CascadeRoutingStrategy ---------------------------------------------------

@pytest.mark.asyncio
async def test_cascade_returns_first_decision_and_skips_later_tiers():
    first, second = Fixed(None), Fixed(RouteDecision(BALANCE, reason="tier2", signals={"x": 1}))
    third = Fixed(RouteDecision(PAYMENTS))
    decision = await CascadeRoutingStrategy([first, second, third]).select(make_ctx())

    assert decision.assistant is BALANCE and decision.reason == "tier2"
    assert decision.signals == {"x": 1, "cascade_tier": 1, "strategy": "Fixed"}
    assert (first.calls, second.calls, third.calls) == (1, 1, 0)


@pytest.mark.asyncio
async def test_cascade_raises_when_all_tiers_abstain():
    with pytest.raises(NoRouteError):
        await CascadeRoutingStrategy([Fixed(None), Fixed(None)]).select(make_ctx())


@pytest.mark.asyncio
async def test_cascade_skips_failing_tiers():
    decision = await CascadeRoutingStrategy([Fixed(error=RuntimeError("boom")), SyncSelect()]).select(make_ctx())
    assert decision.assistant is BALANCE and decision.signals["cascade_tier"] == 1


@pytest.mark.asyncio
async def test_cascade_can_propagate_tier_errors():
    with pytest.raises(RuntimeError):
        await CascadeRoutingStrategy([Fixed(error=RuntimeError("boom"))], skip_failed_tiers=False).select(make_ctx())


def test_cascade_needs_tiers():
    with pytest.raises(ValueError):
        CascadeRoutingStrategy([])


# --- FallbackRoutingStrategy ----------------------------------------------------

@pytest.mark.asyncio
async def test_fallback_prefers_active_agent_then_default():
    strategy = FallbackRoutingStrategy(BALANCE)
    assert (await strategy.select(make_ctx(active_agent=PAYMENTS))).reason == "stay_on_active_agent"
    assert (await strategy.select(make_ctx())).assistant is BALANCE
    always_default = FallbackRoutingStrategy(BALANCE, prefer_active_agent=False)
    assert (await always_default.select(make_ctx(active_agent=PAYMENTS))).assistant is BALANCE


def test_fallback_needs_default():
    with pytest.raises(ValueError):
        FallbackRoutingStrategy(None)


# --- the recommended three-tier cascade -------------------------------------------

def recommended_cascade(adapter):
    def hard_rules(state, flow_lock, active_agent):
        if state.get("human_takeover"):
            return HUMAN
        if flow_lock and active_agent is not None:
            return active_agent
        return None

    return CascadeRoutingStrategy(tiers=[
        LogicRoutingStrategy(hard_rules),
        DecisionModelRoutingStrategy(adapter, human_escalation_handler=HUMAN),
        FallbackRoutingStrategy(BALANCE),
    ])


@pytest.mark.asyncio
async def test_recommended_cascade_hard_rules_win():
    adapter = FakeDecisionAdapter(error=AssertionError("tier 2 must not run"))
    decision = await recommended_cascade(adapter).select(make_ctx(state={"human_takeover": True}, active_agent=PAYMENTS))
    assert decision.assistant is HUMAN and decision.signals["cascade_tier"] == 0
    decision = await recommended_cascade(adapter).select(make_ctx(active_agent=PAYMENTS, flow_lock="payment"))
    assert decision.assistant is PAYMENTS and decision.signals["cascade_tier"] == 0


@pytest.mark.asyncio
async def test_recommended_cascade_decision_model_switches_with_confidence():
    adapter = FakeDecisionAdapter(decision_result({"Payments": 0.05, "Balance": 0.9, "Human": 0.05},
                                                  continuation=0.1, frustration=[1, 0, 0, 0, 0]))
    decision = await recommended_cascade(adapter).select(make_ctx(active_agent=PAYMENTS))
    assert decision.assistant is BALANCE and decision.reason == "intent_switch"
    assert decision.signals["cascade_tier"] == 1


@pytest.mark.asyncio
async def test_recommended_cascade_falls_back_to_active_agent_when_unsure_or_failing():
    unsure = FakeDecisionAdapter(decision_result({"Payments": 0.5, "Balance": 0.5, "Human": 0.0}, continuation=0.5))
    decision = await recommended_cascade(unsure).select(make_ctx(active_agent=PAYMENTS))
    assert decision.assistant is PAYMENTS and decision.signals["cascade_tier"] == 2

    failing = FakeDecisionAdapter(error=TimeoutError())
    decision = await recommended_cascade(failing).select(make_ctx())
    assert decision.assistant is BALANCE and decision.reason == "default"
