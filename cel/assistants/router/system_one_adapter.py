"""``DecisionModelAdapter`` for the System One wire format.

TypeSafe Jev (``POST /v1/systemone``) and Perplexity Decider
(``POST /v1/decisions``, or ``/v1/systemone`` when self-hosted) share this format:
named ``noul``/``choice``/``score`` questions about a ``state``, answered with
probabilities. Uses ``httpx`` directly, imported on first call.
"""
from __future__ import annotations

import os
from typing import Any, Mapping, Optional

from cel.assistants.router.decision_models import (
    BoolAnswer,
    BoolQuestion,
    ChoiceAnswer,
    ChoiceQuestion,
    DecisionAuthError,
    DecisionMalformedResponseError,
    DecisionProviderError,
    DecisionRateLimitError,
    DecisionResult,
    DecisionState,
    DecisionTimeoutError,
    ScoreAnswer,
    ScoreQuestion,
)

TYPESAFE_BASE_URL = "https://api.typesafe.ai"
PERPLEXITY_BASE_URL = "https://api.perplexity.ai"
_DEFAULT_INSTRUCTIONS = {
    BoolQuestion: "Is the answer yes?",
    ChoiceQuestion: "Which option fits best?",
    ScoreQuestion: "Which level fits best?",
}


def question_to_payload(question) -> dict:
    """System One JSON for one typed question."""
    if type(question) not in _DEFAULT_INSTRUCTIONS:
        raise TypeError(f"Unsupported question type: {type(question).__name__}")
    instructions = question.instructions or _DEFAULT_INSTRUCTIONS[type(question)]
    if isinstance(question, BoolQuestion):
        return {"type": "noul", "instructions": instructions}
    if isinstance(question, ChoiceQuestion):
        descriptions = question.descriptions or {}
        criteria = {str(option): descriptions.get(option) or str(option) for option in question.options}
        return {"type": "choice", "instructions": instructions, "criteria": criteria}
    labels = question.labels or [f"Level {i}" for i in range(question.levels)]
    return {"type": "score", "instructions": instructions, "criteria": list(labels)}


def _refused(answer: dict) -> bool:
    return answer.get("type") == "refusal" or bool(answer.get("refused")) or bool(answer.get("block_reason"))


def _parse_bool(answer: dict) -> BoolAnswer:
    if _refused(answer):
        return BoolAnswer(probability=0.0, refused=True)
    return BoolAnswer(probability=float(answer["noul"]))


def _parse_choice(answer: dict) -> ChoiceAnswer:
    if _refused(answer):
        return ChoiceAnswer(value=None, probabilities={}, refused=True)
    probabilities = {str(k): float(v) for k, v in (answer.get("probabilities") or {}).items()}
    value = answer.get("choice")
    if value is None and probabilities:
        value = max(probabilities, key=probabilities.get)
    return ChoiceAnswer(value=value, probabilities=probabilities)


def _parse_score(answer: dict, question: ScoreQuestion) -> ScoreAnswer:
    if _refused(answer):
        return ScoreAnswer(value=0.0, level=0, label=None, probabilities=[], refused=True)
    raw = answer.get("probabilities") or {}
    probabilities = [float(raw.get(str(i), raw.get(i, 0.0))) for i in range(question.levels)]
    level = max(range(len(probabilities)), key=probabilities.__getitem__)
    legend = answer.get("legend") or {}
    label = legend.get(str(level)) or (question.labels[level] if question.labels else None)
    return ScoreAnswer(value=float(answer.get("score", level)), level=level, label=label, probabilities=probabilities)


def parse_answers(body: Any, questions: Mapping[str, Any]) -> DecisionResult:
    """Typed answers from a System One response body."""
    answers_json = body.get("answers") if isinstance(body, dict) else None
    if not isinstance(answers_json, dict):
        raise DecisionMalformedResponseError("Response has no 'answers' object")
    answers = {}
    try:
        for name, question in questions.items():
            answer = answers_json[name]
            if isinstance(question, BoolQuestion):
                answers[name] = _parse_bool(answer)
            elif isinstance(question, ChoiceQuestion):
                answers[name] = _parse_choice(answer)
            else:
                answers[name] = _parse_score(answer, question)
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise DecisionMalformedResponseError(f"Malformed answer: {e!r}") from e
    return DecisionResult(answers=answers, model=body.get("model"))


def _raise_for_status(status: int, detail: str) -> None:
    if status < 400:
        return
    if status in (401, 403):
        raise DecisionAuthError(f"HTTP {status}: {detail}")
    if status == 429:
        raise DecisionRateLimitError(f"HTTP {status}: {detail}")
    raise DecisionProviderError(f"HTTP {status}: {detail}")


class SystemOneDecisionAdapter:
    """Decision adapter for System One providers (TypeSafe Jev, Perplexity Decider).

    Pin a versioned model id (``jev-1.16.0``) when you tune thresholds against it.
    Pass ``http_client`` to reuse one ``httpx.AsyncClient`` across calls.
    """

    def __init__(self,
                 model: str,
                 *,
                 api_key: Optional[str] = None,
                 base_url: str = TYPESAFE_BASE_URL,
                 path: str = "/v1/systemone",
                 http_client: Any = None,
                 extra_headers: Optional[dict] = None):
        self.model = model
        self.api_key = api_key
        self.url = base_url.rstrip("/") + path
        self.http_client = http_client
        self.extra_headers = dict(extra_headers or {})

    @classmethod
    def typesafe(cls, model: str = "jev-1.16.0", *, api_key: Optional[str] = None, **kwargs) -> "SystemOneDecisionAdapter":
        """TypeSafe Jev. Reads ``TYPESAFE_API_KEY`` when ``api_key`` is not given."""
        return cls(model, api_key=api_key or os.getenv("TYPESAFE_API_KEY"), base_url=TYPESAFE_BASE_URL,
                   path="/v1/systemone", **kwargs)

    @classmethod
    def perplexity(cls, model: str = "pplx-decider-v1.3", *, api_key: Optional[str] = None,
                   **kwargs) -> "SystemOneDecisionAdapter":
        """Perplexity Decider. Reads ``PERPLEXITY_API_KEY`` when ``api_key`` is not given."""
        return cls(model, api_key=api_key or os.getenv("PERPLEXITY_API_KEY"), base_url=PERPLEXITY_BASE_URL,
                   path="/v1/decisions", **kwargs)

    def build_payload(self, state: DecisionState, questions: Mapping[str, Any]) -> dict:
        return {
            "model": self.model,
            "state": state.context,
            "questions": {name: question_to_payload(q) for name, q in questions.items()},
        }

    def _headers(self) -> dict:
        headers = {"Content-Type": "application/json", **self.extra_headers}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    async def _post(self, payload: dict, timeout: Optional[float]):
        import httpx

        if self.http_client is not None:
            return await self.http_client.post(self.url, json=payload, headers=self._headers(), timeout=timeout)
        async with httpx.AsyncClient(timeout=timeout) as client:
            return await client.post(self.url, json=payload, headers=self._headers())

    async def decide(self, state: DecisionState, questions: Mapping[str, Any], *,
                     timeout: Optional[float] = None) -> DecisionResult:
        import httpx

        payload = self.build_payload(state, questions)
        try:
            response = await self._post(payload, timeout)
        except httpx.TimeoutException as e:
            raise DecisionTimeoutError(str(e) or "Decision request timed out") from e
        except httpx.HTTPError as e:
            raise DecisionProviderError(f"Decision request failed: {e!r}") from e

        _raise_for_status(response.status_code, response.text[:500])
        try:
            body = response.json()
        except ValueError as e:
            raise DecisionMalformedResponseError("Response is not valid JSON") from e
        return parse_answers(body, questions)
