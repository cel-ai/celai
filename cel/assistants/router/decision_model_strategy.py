"""Fast routing with a typed decision model, with hysteresis (ADR-0001, section 5)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from loguru import logger as log

from cel.assistants.router.decision_models import (
    BoolQuestion,
    ChoiceQuestion,
    DecisionModelAdapter,
    DecisionResult,
    DecisionState,
    ScoreQuestion,
)
from cel.assistants.router.routing import RouteDecision, RoutingContext, find_assistant

CONTINUATION = "is_continuation"
TARGET_AGENT = "target_agent"
FRUSTRATION = "frustration"

FRUSTRATION_LABELS = [
    "Calm or satisfied",
    "Slightly impatient",
    "Annoyed",
    "Frustrated",
    "Very frustrated or asking for a human",
]


def weighted_score(probabilities: list) -> float:
    """Probability-weighted level in [0, 1]: level i of n counts as i / (n - 1)."""
    if len(probabilities) < 2:
        return 0.0
    top = len(probabilities) - 1
    return sum(p * (i / top) for i, p in enumerate(probabilities))


@dataclass
class DecisionModelRoutingStrategy:
    """Route with a typed decision model in one batched call.

    - Stays on the active agent when the message continues its flow
      (``is_continuation`` at or above ``continuation_threshold``).
    - Switches agent only when the best choice reaches ``switch_threshold``.
    - Escalates to ``human_escalation_handler`` when the weighted frustration
      reaches ``frustration_threshold``.
    - Abstains (returns None) below the thresholds and on any error, timeout or
      refusal, so a cascade continues safely.

    Confidence is computed here from the raw probabilities, never taken from the
    provider. ``human_escalation_handler`` must be one of the router's assistants.
    """
    adapter: DecisionModelAdapter
    switch_threshold: float = 0.80
    continuation_threshold: float = 0.70
    frustration_threshold: float = 0.70
    human_escalation_handler: Any = None
    timeout: Optional[float] = 0.5
    stick_on_flow_lock: bool = True

    def build_questions(self, ctx: RoutingContext) -> dict:
        names = [a.name for a in ctx.assistants]
        questions = {
            TARGET_AGENT: ChoiceQuestion(
                options=names,
                instructions="Which assistant should handle the latest user message?",
                descriptions={a.name: f"{a.name}: {a.description or ''}".strip() for a in ctx.assistants},
            ),
        }
        if ctx.active_agent is not None:
            questions[CONTINUATION] = BoolQuestion(
                instructions=(f"Does the latest user message continue the conversation the assistant "
                              f"'{ctx.active_agent.name}' is having (for example, answering its question)?"),
            )
        if self.human_escalation_handler is not None:
            questions[FRUSTRATION] = ScoreQuestion(
                levels=len(FRUSTRATION_LABELS),
                instructions="How frustrated is the user in the latest messages?",
                labels=list(FRUSTRATION_LABELS),
            )
        return questions

    async def select(self, ctx: RoutingContext) -> Optional[RouteDecision]:
        if self.stick_on_flow_lock and ctx.flow_lock and ctx.active_agent is not None:
            return RouteDecision(assistant=ctx.active_agent, confidence=1.0, reason="flow_lock",
                                 signals={"flow_lock": ctx.flow_lock})

        questions = self.build_questions(ctx)
        try:
            result = await self.adapter.decide(
                state=DecisionState(context=ctx.context_window or ctx.text),
                questions=questions,
                timeout=self.timeout,
            )
            return self.decide_from(result, ctx)
        except Exception as e:
            log.warning(f"DecisionModelRoutingStrategy abstains after error: {type(e).__name__}: {e}")
            return None

    def decide_from(self, result: DecisionResult, ctx: RoutingContext) -> Optional[RouteDecision]:
        answers = result.answers
        if any(getattr(answer, "refused", False) for answer in answers.values()):
            log.warning("DecisionModelRoutingStrategy abstains: the decision model refused to answer")
            return None
        return (self._escalation(answers)
                or self._continuation(answers, ctx)
                or self._switch(answers, ctx))

    def _escalation(self, answers: dict) -> Optional[RouteDecision]:
        if self.human_escalation_handler is None or FRUSTRATION not in answers:
            return None
        frustration = weighted_score(answers[FRUSTRATION].probabilities)
        if frustration < self.frustration_threshold:
            return None
        return RouteDecision(assistant=self.human_escalation_handler, confidence=frustration,
                             reason="high_frustration", signals={"frustration": frustration})

    def _continuation(self, answers: dict, ctx: RoutingContext) -> Optional[RouteDecision]:
        if ctx.active_agent is None or CONTINUATION not in answers:
            return None
        probability = answers[CONTINUATION].probability
        if probability < self.continuation_threshold:
            return None
        return RouteDecision(assistant=ctx.active_agent, confidence=probability, reason="continuation",
                             signals={"continuation": probability})

    def _switch(self, answers: dict, ctx: RoutingContext) -> Optional[RouteDecision]:
        probabilities = answers[TARGET_AGENT].probabilities
        if not probabilities:
            return None
        best_option = max(probabilities, key=probabilities.get)
        best_probability = probabilities[best_option]
        target = find_assistant(best_option, ctx.assistants)
        if target is None or best_probability < self.switch_threshold:
            return None
        reason = "intent_switch" if ctx.active_agent not in (None, target) else "intent_match"
        return RouteDecision(assistant=target, confidence=best_probability, reason=reason,
                             signals={"choice_probabilities": dict(probabilities)})
