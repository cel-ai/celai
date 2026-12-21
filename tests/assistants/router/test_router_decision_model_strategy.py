import asyncio

import pytest

from cel.assistants.router.decision_model_strategy import (
    CONTINUATION,
    FRUSTRATION,
    TARGET_AGENT,
    DecisionModelRoutingStrategy,
    weighted_score,
)
from cel.assistants.router.decision_models import (
    BoolQuestion,
    ChoiceQuestion,
    DecisionAuthError,
    DecisionMalformedResponseError,
    DecisionProviderError,
    DecisionRateLimitError,
    DecisionResult,
    DecisionTimeoutError,
    ScoreQuestion,
)
from cel.assistants.router.routing import RoutingContext, build_context_window
from tests.assistants.router.support import FakeAssistant, FakeDecisionAdapter, FakeLead, decision_result

PAYMENTS = FakeAssistant("Payments", "Sends money")
BALANCE = FakeAssistant("Balance", "Answers balance questions")
HUMAN = FakeAssistant("Human", "A human agent")
ASSISTANTS = [PAYMENTS, BALANCE, HUMAN]


def make_ctx(text="200", active_agent=None, flow_lock=None):
    state = {"active_agent": getattr(active_agent, "name", None), "flow_lock": flow_lock}
    return RoutingContext(lead=FakeLead(), text=text, raw_message=None, state=state, history=[],
                          assistants=ASSISTANTS, active_agent=active_agent, flow_lock=flow_lock,
                          context_window=build_context_window([], state, text=text))


@pytest.mark.parametrize("probabilities, expected", [
    ([1, 0, 0, 0, 0], 0.0), ([0, 0, 0, 0, 1], 1.0), ([0, 0, 1, 0, 0], 0.5), ([0.5, 0.5], 0.5), ([1.0], 0.0), ([], 0.0),
])
def test_weighted_score(probabilities, expected):
    assert weighted_score(probabilities) == pytest.approx(expected)


@pytest.mark.asyncio
async def test_switches_only_above_switch_threshold():
    adapter = FakeDecisionAdapter(decision_result({"Payments": 0.1, "Balance": 0.85, "Human": 0.05}, continuation=0.2))
    decision = await DecisionModelRoutingStrategy(adapter).select(make_ctx(active_agent=PAYMENTS))
    assert decision.assistant is BALANCE
    assert decision.confidence == 0.85 and decision.reason == "intent_switch"
    assert decision.signals["choice_probabilities"]["Balance"] == 0.85


@pytest.mark.asyncio
async def test_first_assignment_is_an_intent_match():
    adapter = FakeDecisionAdapter(decision_result({"Payments": 0.9, "Balance": 0.1, "Human": 0.0}))
    decision = await DecisionModelRoutingStrategy(adapter).select(make_ctx())
    assert decision.assistant is PAYMENTS and decision.reason == "intent_match"


@pytest.mark.asyncio
async def test_abstains_below_switch_threshold():
    adapter = FakeDecisionAdapter(decision_result({"Payments": 0.4, "Balance": 0.6, "Human": 0.0}, continuation=0.3))
    assert await DecisionModelRoutingStrategy(adapter).select(make_ctx(active_agent=PAYMENTS)) is None


@pytest.mark.asyncio
async def test_short_reply_continues_with_the_active_agent():
    # The "200" problem: the decision model sees the payment question in the window.
    adapter = FakeDecisionAdapter(decision_result({"Payments": 0.3, "Balance": 0.7, "Human": 0.0}, continuation=0.92))
    decision = await DecisionModelRoutingStrategy(adapter).select(make_ctx("200", active_agent=PAYMENTS))
    assert decision.assistant is PAYMENTS
    assert decision.reason == "continuation" and decision.confidence == 0.92


@pytest.mark.asyncio
async def test_high_frustration_escalates_to_human():
    adapter = FakeDecisionAdapter(decision_result({"Payments": 0.9, "Balance": 0.1, "Human": 0.0},
                                                  continuation=0.95, frustration=[0, 0, 0, 0.2, 0.8]))
    strategy = DecisionModelRoutingStrategy(adapter, human_escalation_handler=HUMAN)
    decision = await strategy.select(make_ctx(active_agent=PAYMENTS))
    assert decision.assistant is HUMAN and decision.reason == "high_frustration"
    assert decision.signals["frustration"] == pytest.approx(0.95)


@pytest.mark.asyncio
async def test_low_frustration_does_not_escalate():
    adapter = FakeDecisionAdapter(decision_result({"Payments": 0.9, "Balance": 0.1, "Human": 0.0},
                                                  frustration=[0.9, 0.1, 0, 0, 0]))
    strategy = DecisionModelRoutingStrategy(adapter, human_escalation_handler=HUMAN)
    assert (await strategy.select(make_ctx())).assistant is PAYMENTS


@pytest.mark.asyncio
async def test_builds_one_batched_request_with_typed_questions():
    adapter = FakeDecisionAdapter(decision_result({"Payments": 0.9, "Balance": 0.1, "Human": 0.0}, continuation=0.9))
    strategy = DecisionModelRoutingStrategy(adapter, human_escalation_handler=HUMAN, timeout=0.25)
    ctx = make_ctx(active_agent=PAYMENTS)
    await strategy.select(ctx)

    request = adapter.requests[0]
    assert request["timeout"] == 0.25
    assert request["state"].context == ctx.context_window
    questions = request["questions"]
    assert isinstance(questions[CONTINUATION], BoolQuestion) and "Payments" in questions[CONTINUATION].instructions
    assert isinstance(questions[TARGET_AGENT], ChoiceQuestion)
    assert questions[TARGET_AGENT].options == ["Payments", "Balance", "Human"]
    assert "Sends money" in questions[TARGET_AGENT].descriptions["Payments"]
    assert isinstance(questions[FRUSTRATION], ScoreQuestion) and questions[FRUSTRATION].levels == 5


@pytest.mark.asyncio
async def test_skips_questions_that_cannot_change_the_decision():
    adapter = FakeDecisionAdapter(decision_result({"Payments": 0.9, "Balance": 0.1, "Human": 0.0}))
    await DecisionModelRoutingStrategy(adapter).select(make_ctx())
    assert set(adapter.requests[0]["questions"]) == {TARGET_AGENT}


@pytest.mark.asyncio
async def test_flow_lock_keeps_the_active_agent_without_a_model_call():
    adapter = FakeDecisionAdapter(error=AssertionError("must not be called"))
    decision = await DecisionModelRoutingStrategy(adapter).select(make_ctx(active_agent=PAYMENTS, flow_lock="payment"))
    assert decision.assistant is PAYMENTS and decision.reason == "flow_lock"
    assert adapter.requests == []


@pytest.mark.asyncio
async def test_flow_lock_shortcut_can_be_disabled():
    adapter = FakeDecisionAdapter(decision_result({"Payments": 0.1, "Balance": 0.9, "Human": 0.0}, continuation=0.1))
    strategy = DecisionModelRoutingStrategy(adapter, stick_on_flow_lock=False)
    assert (await strategy.select(make_ctx(active_agent=PAYMENTS, flow_lock="payment"))).assistant is BALANCE


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [
    DecisionTimeoutError("slow"), DecisionAuthError("bad key"), DecisionRateLimitError("429"),
    DecisionProviderError("500"), DecisionMalformedResponseError("junk"), asyncio.TimeoutError(), RuntimeError("boom"),
])
async def test_abstains_on_any_error(error):
    assert await DecisionModelRoutingStrategy(FakeDecisionAdapter(error=error)).select(make_ctx()) is None


@pytest.mark.asyncio
async def test_abstains_on_refusal():
    adapter = FakeDecisionAdapter(decision_result({"Payments": 0.99, "Balance": 0.01, "Human": 0.0}, refused=True))
    assert await DecisionModelRoutingStrategy(adapter).select(make_ctx()) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [
    DecisionResult(answers={}),
    decision_result({"Somebody else": 0.99}),
])
async def test_abstains_on_missing_answers_or_unknown_options(result):
    assert await DecisionModelRoutingStrategy(FakeDecisionAdapter(result)).select(make_ctx()) is None


@pytest.mark.asyncio
async def test_abstains_on_empty_choice_probabilities():
    result = decision_result({"Payments": 1.0})
    result.answers[TARGET_AGENT].probabilities = {}
    assert await DecisionModelRoutingStrategy(FakeDecisionAdapter(result)).select(make_ctx()) is None


@pytest.mark.asyncio
async def test_falls_back_to_text_when_there_is_no_context_window():
    adapter = FakeDecisionAdapter(decision_result({"Payments": 0.9, "Balance": 0.1, "Human": 0.0}))
    ctx = make_ctx("hello")
    ctx.context_window = None
    await DecisionModelRoutingStrategy(adapter).select(ctx)
    assert adapter.requests[0]["state"].context == "hello"
