import json

import httpx
import pytest

from cel.assistants.router.decision_models import (
    BoolAnswer,
    BoolQuestion,
    ChoiceQuestion,
    DecisionAuthError,
    DecisionMalformedResponseError,
    DecisionModelAdapter,
    DecisionProviderError,
    DecisionRateLimitError,
    DecisionState,
    DecisionTimeoutError,
    ScoreQuestion,
)
from cel.assistants.router.system_one_adapter import (
    SystemOneDecisionAdapter,
    parse_answers,
    question_to_payload,
)

QUESTIONS = {
    "is_continuation": BoolQuestion(instructions="Continues?"),
    "target_agent": ChoiceQuestion(options=["Payments", "Balance"], instructions="Who?",
                                   descriptions={"Payments": "Sends money"}),
    "frustration": ScoreQuestion(levels=3, instructions="How frustrated?", labels=["Calm", "Annoyed", "Angry"]),
}

OK_BODY = {
    "model": "jev-1.16.0",
    "answers": {
        "is_continuation": {"type": "noul", "noul": 0.91},
        "target_agent": {"type": "choice", "choice": "Payments", "confidence": 0.7,
                         "probabilities": {"Payments": 0.85, "Balance": 0.15}},
        "frustration": {"type": "score", "score": 0.3, "confidence": 0.6,
                        "legend": {"0": "Calm", "1": "Annoyed", "2": "Angry"},
                        "probabilities": {"0": 0.75, "1": 0.2, "2": 0.05}},
    },
    "usage": {"input_tokens": 10, "output_tokens": 3},
}


def adapter_with(handler, **kwargs):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return SystemOneDecisionAdapter("jev-1.16.0", api_key="test-key", http_client=client, **kwargs)


def test_question_payloads():
    assert question_to_payload(QUESTIONS["is_continuation"]) == {"type": "noul", "instructions": "Continues?"}
    assert question_to_payload(QUESTIONS["target_agent"]) == {
        "type": "choice", "instructions": "Who?", "criteria": {"Payments": "Sends money", "Balance": "Balance"},
    }
    assert question_to_payload(QUESTIONS["frustration"]) == {
        "type": "score", "instructions": "How frustrated?", "criteria": ["Calm", "Annoyed", "Angry"],
    }
    assert question_to_payload(BoolQuestion())["instructions"]
    assert question_to_payload(ScoreQuestion(levels=2))["criteria"] == ["Level 0", "Level 1"]
    with pytest.raises(TypeError):
        question_to_payload(object())


def test_score_question_validates_levels():
    with pytest.raises(ValueError):
        ScoreQuestion(levels=1)
    with pytest.raises(ValueError):
        ScoreQuestion(levels=3, labels=["a"])


def test_adapter_satisfies_protocol():
    assert isinstance(SystemOneDecisionAdapter("jev-1.16.0"), DecisionModelAdapter)


@pytest.mark.asyncio
async def test_decide_sends_system_one_request_and_parses_answers():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json=OK_BODY)

    result = await adapter_with(handler).decide(DecisionState(context=[{"role": "user", "text": "200"}]),
                                                QUESTIONS, timeout=0.5)

    request = requests[0]
    assert str(request.url) == "https://api.typesafe.ai/v1/systemone"
    assert request.headers["Authorization"] == "Bearer test-key"
    body = json.loads(request.content)
    assert body["model"] == "jev-1.16.0"
    assert body["state"] == [{"role": "user", "text": "200"}]
    assert set(body["questions"]) == set(QUESTIONS)

    assert result.model == "jev-1.16.0"
    assert result.answers["is_continuation"] == BoolAnswer(probability=0.91)
    choice = result.answers["target_agent"]
    assert choice.value == "Payments" and choice.probabilities == {"Payments": 0.85, "Balance": 0.15}
    score = result.answers["frustration"]
    assert score.level == 0 and score.label == "Calm" and score.value == 0.3
    assert score.probabilities == [0.75, 0.2, 0.05]


def test_parse_answers_handles_refusals_and_missing_choice():
    body = {"answers": {
        "is_continuation": {"type": "refusal"},
        "target_agent": {"type": "choice", "probabilities": {"Payments": 0.2, "Balance": 0.8}},
        "frustration": {"type": "score", "block_reason": "SAFETY"},
    }}
    result = parse_answers(body, QUESTIONS)
    assert result.answers["is_continuation"].refused
    assert result.answers["target_agent"].value == "Balance"
    assert result.answers["frustration"].refused


@pytest.mark.parametrize("body", [{}, {"answers": []}, {"answers": {"is_continuation": {"type": "noul"}}}, []])
def test_parse_answers_rejects_malformed_bodies(body):
    with pytest.raises(DecisionMalformedResponseError):
        parse_answers(body, QUESTIONS)


@pytest.mark.asyncio
@pytest.mark.parametrize("status, error", [
    (401, DecisionAuthError), (403, DecisionAuthError), (429, DecisionRateLimitError),
    (400, DecisionProviderError), (422, DecisionProviderError), (500, DecisionProviderError),
    (529, DecisionProviderError),
])
async def test_http_errors_map_to_typed_errors(status, error):
    adapter = adapter_with(lambda request: httpx.Response(status, json={"detail": "nope"}))
    with pytest.raises(error):
        await adapter.decide(DecisionState(context="x"), QUESTIONS)


@pytest.mark.asyncio
async def test_timeouts_and_connection_errors_map_to_typed_errors():
    def timeout(request):
        raise httpx.ReadTimeout("slow", request=request)

    def broken(request):
        raise httpx.ConnectError("down", request=request)

    with pytest.raises(DecisionTimeoutError):
        await adapter_with(timeout).decide(DecisionState(context="x"), QUESTIONS)
    with pytest.raises(DecisionProviderError):
        await adapter_with(broken).decide(DecisionState(context="x"), QUESTIONS)


@pytest.mark.asyncio
async def test_invalid_json_is_malformed():
    adapter = adapter_with(lambda request: httpx.Response(200, content=b"not json"))
    with pytest.raises(DecisionMalformedResponseError):
        await adapter.decide(DecisionState(context="x"), QUESTIONS)


@pytest.mark.asyncio
async def test_without_http_client_a_client_per_call_is_used(monkeypatch):
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=OK_BODY))
    real_client = httpx.AsyncClient

    def client_factory(**kwargs):
        assert kwargs["timeout"] == 0.25
        return real_client(transport=transport, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client_factory)
    result = await SystemOneDecisionAdapter("jev-1.16.0").decide(DecisionState(context="x"), QUESTIONS, timeout=0.25)
    assert result.answers["target_agent"].value == "Payments"


def test_factories_read_api_keys_from_environment(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "ts-key")
    monkeypatch.setenv("PERPLEXITY_API_KEY", "pplx-key")

    typesafe = SystemOneDecisionAdapter.typesafe()
    assert typesafe.url == "https://api.typesafe.ai/v1/systemone"
    assert typesafe.model == "jev-1.16.0" and typesafe.api_key == "ts-key"

    perplexity = SystemOneDecisionAdapter.perplexity(api_key="explicit")
    assert perplexity.url == "https://api.perplexity.ai/v1/decisions"
    assert perplexity.model == "pplx-decider-v1.3" and perplexity.api_key == "explicit"


@pytest.mark.asyncio
async def test_self_hosted_endpoint_without_key_sends_no_authorization():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=OK_BODY)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = SystemOneDecisionAdapter("perplexity-ai/pplx-decider-v1-27b", base_url="http://decider.local:30000/",
                                       http_client=client)
    await adapter.decide(DecisionState(context="x"), QUESTIONS)
    assert str(seen[0].url) == "http://decider.local:30000/v1/systemone"
    assert "Authorization" not in seen[0].headers
