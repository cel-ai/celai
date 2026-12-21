import asyncio
import warnings
from types import SimpleNamespace

import pytest

import cel
from cel.assistants.router.agentic_router import AgenticRouter
from cel.assistants.router.llm_intent_strategy import LLMIntentRoutingStrategy
from cel.assistants.router.logic_router import LogicRouter
from cel.assistants.router.logic_strategy import LogicRoutingStrategy
from cel.assistants.router.router_assistant import RouterAssistant
from cel.assistants.router.routing import NoRouteError
from cel.gateway.model.message import Message
from cel.prompt.prompt_template import PromptTemplate
from cel.stores.history.history_inmemory_provider import InMemoryHistoryProvider
from cel.stores.state.state_inmemory_provider import InMemoryStateProvider
from tests.assistants.router.support import FakeAssistant, FakeLead, collect, lc_entry, message


class EchoLLM:
    def __init__(self, reply):
        self.reply = reply
        self.prompts = []

    async def ainvoke(self, prompt):
        self.prompts.append(prompt)
        await asyncio.sleep(0)
        return SimpleNamespace(content=self.reply)


@pytest.fixture
def agents():
    return (FakeAssistant("Onboarding", prompt=PromptTemplate("Onboard the user. " * 30)),
            FakeAssistant("Balance Agent", "Answers questions about account balances"))


def logic_router(agents, selector, **kwargs):
    with pytest.warns(DeprecationWarning, match="LogicRouter is deprecated"):
        return LogicRouter(assistants=list(agents), assistant_selector_func=selector, **kwargs)


def agentic_router(agents, **kwargs):
    with pytest.warns(DeprecationWarning, match="AgenticRouter is deprecated"):
        return AgenticRouter(assistants=list(agents), **kwargs)


# --- LogicRouter ---------------------------------------------------------------------

def test_logic_router_is_a_router_assistant_with_a_logic_strategy(agents):
    router = logic_router(agents, lambda state: agents[0])
    assert isinstance(router, RouterAssistant) and isinstance(router.strategy, LogicRoutingStrategy)
    assert router.name == "Logic Router Assistant"
    assert router._assistants == list(agents)
    assert cel.LogicRouter is LogicRouter


def test_logic_router_warning_points_at_the_caller(agents):
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        LogicRouter(assistants=list(agents), assistant_selector_func=lambda: agents[0])
    assert caught[0].filename == __file__


def test_logic_router_rejects_non_callable_selector(agents):
    with pytest.warns(DeprecationWarning), pytest.raises(TypeError):
        LogicRouter(assistants=list(agents), assistant_selector_func=None)


@pytest.mark.asyncio
async def test_logic_router_keeps_the_0_9_selector_contract(agents):
    onboarding, balance = agents
    history, state = InMemoryHistoryProvider(), InMemoryStateProvider()
    received = {}

    def select_agent(lead, session_id, message, state, assistants):
        received.update(lead=lead, session_id=session_id, message=message, assistants=assistants)
        return balance if state.get("is_registered") else onboarding

    router = logic_router(agents, select_agent, history_store=history, state_store=state)
    assert onboarding._state_store is state and balance._history_store is history

    await collect(router.new_message(message("hi")))
    assert onboarding.calls == [("new_message", "hi")]
    assert isinstance(received["message"], Message) and received["message"].text == "hi"
    assert received["session_id"] == "session-1" and received["assistants"] == list(agents)

    await state.set_key_value("session-1", "is_registered", True)
    await collect(router.new_message(message("my balance")))
    assert balance.calls == [("new_message", "my balance")]


@pytest.mark.asyncio
async def test_logic_router_supports_keyword_only_selectors(agents):
    router = logic_router(agents, lambda *, state: agents[1])
    assert await router.get_assistant(FakeLead(), message("hi")) is agents[1]
    assert await router.get_assistant(FakeLead(), "hi") is agents[1]


@pytest.mark.asyncio
async def test_logic_router_writes_no_routing_state(agents):
    router = logic_router(agents, lambda: agents[0])
    await collect(router.new_message(message("hi")))
    assert await router._state_store.get_store("session-1") is None


@pytest.mark.asyncio
async def test_logic_router_selector_errors_raise(agents):
    def broken(state):
        raise KeyError("missing")

    router = logic_router(agents, broken)
    with pytest.raises(NoRouteError) as info:
        await collect(router.new_message(message("hi")))
    assert isinstance(info.value.__cause__, KeyError)


@pytest.mark.asyncio
async def test_logic_router_set_and_prompt_commands_are_fixed(agents):
    router = logic_router(agents, lambda: agents[0])
    lead = FakeLead()
    assert await collect(router.process_client_command(lead, "set", ["plan", "gold"])) == ["State updated: plan: gold"]
    assert await router._state_store.get_store("session-1") == {"plan": "gold"}
    lines = await collect(router.process_client_command(lead, "prompt", []))
    assert lines[1] == ("Onboard the user. " * 30)[:250]


# --- AgenticRouter ---------------------------------------------------------------------

def test_agentic_router_is_a_router_assistant_with_an_llm_strategy(agents):
    llm = EchoLLM("Balance Agent")
    router = agentic_router(agents, llm=llm, history_length=5, default_assistant=1)
    assert isinstance(router.strategy, LLMIntentRoutingStrategy)
    assert router.name == "Router Assistant"
    assert router._current_assistant is agents[1] and router.fallback_assistant is agents[1]
    assert router._history_length == 5 and router.context_turns == 3 and router._llm is llm
    assert cel.AgenticRouter is AgenticRouter


@pytest.mark.parametrize("kwargs, error", [({"default_assistant": 2}, ValueError), ({"default_assistant": -1}, ValueError)])
def test_agentic_router_validates_default_index(agents, kwargs, error):
    with pytest.warns(DeprecationWarning), pytest.raises(error):
        AgenticRouter(assistants=list(agents), **kwargs)


def test_agentic_router_requires_assistants():
    with pytest.warns(DeprecationWarning), pytest.raises(ValueError):
        AgenticRouter(assistants=[])


@pytest.mark.asyncio
async def test_agentic_router_matches_answers_with_trailing_whitespace(agents):
    llm = EchoLLM("Balance Agent\n")
    router = agentic_router(agents, llm=llm)
    await collect(router.new_message(message("how much money do I have?")))
    assert agents[1].calls == [("new_message", "how much money do I have?")]
    assert "Balance Agent: Answers questions about account balances" in llm.prompts[0]


@pytest.mark.asyncio
async def test_agentic_router_unknown_answer_goes_to_default(agents):
    router = agentic_router(agents, llm=EchoLLM("Mystery Agent"), default_assistant=0)
    await collect(router.new_message(message("hello")))
    assert agents[0].calls == [("new_message", "hello")]


@pytest.mark.asyncio
async def test_agentic_router_does_not_block_the_event_loop(agents):
    class SlowLLM:
        async def ainvoke(self, prompt):
            await asyncio.sleep(0.2)
            return SimpleNamespace(content="Balance Agent")

    router = agentic_router(agents, llm=SlowLLM())
    started = asyncio.get_running_loop().time()
    await asyncio.gather(*(router.get_assistant(FakeLead(f"s{i}"), "hi") for i in range(5)))
    assert asyncio.get_running_loop().time() - started < 0.6


@pytest.mark.asyncio
async def test_agentic_router_legacy_helpers(agents):
    history = InMemoryHistoryProvider()
    router = agentic_router(agents, llm=EchoLLM("Balance Agent"), history_store=history, history_length=2)
    for role, text in [("human", "one"), ("ai", "two"), ("tool", "skip"), ("human", "three")]:
        await history.append_to_history("session-1", lc_entry(role, text))

    dialog = await router.build_dialog(FakeLead(), "four")
    assert dialog == [{"role": "ai", "text": "two"}, {"role": "human", "text": "three"}, {"role": "user", "text": "four"}]
    assert await router.format_dialog_to_plain_text(dialog) == "ai: two\nhuman: three\nuser: four"
    assert await router.infer_best_assistant("user: balance?") is agents[1]

    unsure = agentic_router(agents, llm=EchoLLM("NONE"), default_assistant=1)
    assert await unsure.infer_best_assistant("user: hi") is agents[1]


@pytest.mark.asyncio
async def test_agentic_router_writes_no_routing_state(agents):
    router = agentic_router(agents, llm=EchoLLM("Balance Agent"))
    await collect(router.new_message(message("hi")))
    assert await router._state_store.get_store("session-1") is None
