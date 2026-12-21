import asyncio
import time
from types import SimpleNamespace

import pytest

from cel.assistants.router.llm_intent_strategy import LLMIntentRoutingStrategy, parse_llm_choice
from cel.assistants.router.routing import RoutingContext, build_context_window
from tests.assistants.router.support import FakeAssistant, FakeLead, lc_entry

BALANCE = FakeAssistant("Balance Agent", "Answers questions about account balances")
TRANSFER = FakeAssistant("Transfer Agent", "Sends money to other people")
ASSISTANTS = [BALANCE, TRANSFER]


class AsyncLLM:
    def __init__(self, reply="Balance Agent", delay=0.0, error=None):
        self.reply = reply
        self.delay = delay
        self.error = error
        self.prompts = []

    async def ainvoke(self, prompt):
        self.prompts.append(prompt)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return SimpleNamespace(content=self.reply)


class SyncOnlyLLM:
    def __init__(self, reply="Transfer Agent", delay=0.2):
        self.reply = reply
        self.delay = delay

    def invoke(self, prompt):
        time.sleep(self.delay)
        return SimpleNamespace(content=self.reply)


class StructuredLLM(AsyncLLM):
    def __init__(self, choice, fail_with=None):
        super().__init__()
        self.choice = choice
        self.fail_with = fail_with
        self.schemas = []

    def with_structured_output(self, schema):
        self.schemas.append(schema)
        outer = self

        class Runnable:
            async def ainvoke(self, prompt):
                if outer.fail_with is not None:
                    raise outer.fail_with
                return schema(**outer.choice)

        return Runnable()


def make_ctx(text="how much money do I have?", history=None, active_agent=None):
    state = {"active_agent": getattr(active_agent, "name", None)}
    return RoutingContext(lead=FakeLead(), text=text, raw_message=None, state=state, history=history or [],
                          assistants=ASSISTANTS, active_agent=active_agent,
                          context_window=build_context_window(history or [], state, text=text))


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["Balance Agent", "Balance Agent\n", "  balance agent. ", '"Balance Agent"'])
async def test_plain_answers_are_normalized(reply):
    decision = await LLMIntentRoutingStrategy(AsyncLLM(reply)).select(make_ctx())
    assert decision.assistant is BALANCE and decision.reason == "llm_intent"


@pytest.mark.asyncio
async def test_json_answer_carries_confidence_and_reason():
    llm = AsyncLLM('Sure: {"assistant": "Transfer Agent", "confidence": 0.82, "reason": "wants to send money"}')
    decision = await LLMIntentRoutingStrategy(llm).select(make_ctx("send 50 to Ana"))
    assert decision.assistant is TRANSFER
    assert decision.confidence == 0.82 and decision.signals == {"llm_reason": "wants to send money"}


@pytest.mark.asyncio
async def test_prompt_lists_descriptions_dialog_and_active_agent():
    llm = AsyncLLM()
    history = [lc_entry("human", "hi"), lc_entry("ai", "Hello! How can I help?")]
    await LLMIntentRoutingStrategy(llm).select(make_ctx("my balance?", history=history, active_agent=TRANSFER))
    prompt = llm.prompts[0]
    assert "- Balance Agent: Answers questions about account balances" in prompt
    assert "- Transfer Agent: Sends money to other people" in prompt
    assert "user: hi\nassistant: Hello! How can I help?\nuser: my balance?" in prompt
    assert "Currently active assistant: Transfer Agent" in prompt


@pytest.mark.asyncio
async def test_structured_output_is_used_when_available():
    llm = StructuredLLM({"assistant": "Transfer Agent", "confidence": 0.9, "reason": "transfer"})
    decision = await LLMIntentRoutingStrategy(llm).select(make_ctx())
    assert decision.assistant is TRANSFER and decision.confidence == 0.9
    assert len(llm.schemas) == 1
    await LLMIntentRoutingStrategy(llm).select(make_ctx())
    assert llm.prompts == []


@pytest.mark.asyncio
async def test_structured_output_failure_falls_back_to_text():
    llm = StructuredLLM({"assistant": "Transfer Agent"}, fail_with=NotImplementedError())
    llm.reply = "Balance Agent"
    decision = await LLMIntentRoutingStrategy(llm).select(make_ctx())
    assert decision.assistant is BALANCE


@pytest.mark.asyncio
async def test_structured_output_can_be_disabled():
    llm = StructuredLLM({"assistant": "Transfer Agent"})
    decision = await LLMIntentRoutingStrategy(llm, use_structured_output=False).select(make_ctx())
    assert decision.assistant is BALANCE and llm.schemas == []


@pytest.mark.asyncio
async def test_unavailable_structured_output_is_remembered():
    class Broken(AsyncLLM):
        def with_structured_output(self, schema):
            raise NotImplementedError

    strategy = LLMIntentRoutingStrategy(Broken("Balance Agent"))
    assert (await strategy.select(make_ctx())).assistant is BALANCE
    assert strategy.use_structured_output is False


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["NONE", "Default Agent", "Nobody", ""])
async def test_unclear_answers_use_default_or_abstain(reply):
    with_default = await LLMIntentRoutingStrategy(AsyncLLM(reply), default_assistant=TRANSFER).select(make_ctx())
    assert with_default.assistant is TRANSFER and with_default.reason == "llm_default"
    assert await LLMIntentRoutingStrategy(AsyncLLM(reply)).select(make_ctx()) is None


@pytest.mark.asyncio
async def test_llm_errors_use_default_or_abstain():
    failing = AsyncLLM(error=RuntimeError("API down"))
    decision = await LLMIntentRoutingStrategy(failing, default_assistant=BALANCE).select(make_ctx())
    assert decision.assistant is BALANCE and decision.reason == "llm_error"
    assert decision.signals == {"error": "RuntimeError"}
    assert await LLMIntentRoutingStrategy(failing).select(make_ctx()) is None


@pytest.mark.asyncio
async def test_slow_llm_times_out():
    strategy = LLMIntentRoutingStrategy(AsyncLLM(delay=1.0), default_assistant=TRANSFER, timeout=0.05)
    decision = await strategy.select(make_ctx())
    assert decision.reason == "llm_error" and decision.signals == {"error": "TimeoutError"}


async def _ticks_while(coro, interval=0.01):
    ticks = 0
    done = asyncio.Event()

    async def ticker():
        nonlocal ticks
        while not done.is_set():
            ticks += 1
            await asyncio.sleep(interval)

    task = asyncio.create_task(ticker())
    try:
        result = await coro
    finally:
        done.set()
        await task
    return result, ticks


@pytest.mark.asyncio
async def test_sync_only_llm_runs_off_the_event_loop():
    strategy = LLMIntentRoutingStrategy(SyncOnlyLLM(delay=0.2))
    decision, ticks = await _ticks_while(strategy.select(make_ctx()))
    assert decision.assistant is TRANSFER
    assert ticks >= 5


@pytest.mark.asyncio
async def test_async_llm_is_awaited_and_concurrent_routes_overlap():
    strategy = LLMIntentRoutingStrategy(AsyncLLM(delay=0.2))
    started = time.perf_counter()
    decisions = await asyncio.gather(*(strategy.select(make_ctx()) for _ in range(5)))
    assert all(d.assistant is BALANCE for d in decisions)
    assert time.perf_counter() - started < 0.6


def test_default_llm_is_created_lazily(monkeypatch):
    import langchain_openai

    created = []

    class FakeChatOpenAI:
        def __init__(self, **kwargs):
            created.append(kwargs)

    monkeypatch.setattr(langchain_openai, "ChatOpenAI", FakeChatOpenAI)
    strategy = LLMIntentRoutingStrategy(model="gpt-test")
    assert created == []
    assert isinstance(strategy.llm, FakeChatOpenAI)
    assert strategy.llm is strategy.llm
    assert created == [{"model": "gpt-test", "temperature": 0, "max_tokens": 150}]


@pytest.mark.parametrize("result, expected", [
    ({"assistant": "A"}, {"assistant": "A"}),
    (SimpleNamespace(content='{"assistant": "A", "confidence": 1}'), {"assistant": "A", "confidence": 1}),
    (SimpleNamespace(content="A {not json}"), {"assistant": "A {not json}"}),
    (SimpleNamespace(content="[1, 2]"), {"assistant": "[1, 2]"}),
    ("raw string", {"assistant": "raw string"}),
])
def test_parse_llm_choice(result, expected):
    assert parse_llm_choice(result) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("confidence, expected", [(2, 1.0), (-1, 0.0), ("high", None), (None, None)])
async def test_confidence_is_clamped(confidence, expected):
    llm = StructuredLLM({"assistant": "Balance Agent", "confidence": confidence})
    assert (await LLMIntentRoutingStrategy(llm).select(make_ctx())).confidence == expected
