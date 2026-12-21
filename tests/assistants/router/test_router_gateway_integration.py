"""End to end: MessageGateway -> RouterAssistant -> child assistant -> connector."""
import contextlib

import pytest

import cel.gateway.message_gateway as mg
from cel import CascadeRoutingStrategy, FallbackRoutingStrategy, LogicRoutingStrategy, MessageGateway, RouterAssistant
from cel import StreamMode
from cel.assistants.router import DecisionModelRoutingStrategy
from cel.gateway.model.base_connector import BaseConnector
from cel.stores.history.history_inmemory_provider import InMemoryHistoryProvider
from cel.stores.state.state_inmemory_provider import InMemoryStateProvider
from tests.assistants.router.support import (
    FakeAssistant,
    FakeDecisionAdapter,
    FakeLead,
    decision_result,
    message,
)


class RecordingConnector(BaseConnector):
    def __init__(self):
        self.sent = []

    def name(self):
        return "fake"

    def get_router(self):
        return None

    def set_gateway(self, gateway):
        self.gateway = gateway

    async def send_typing_action(self, lead):
        pass

    async def send_message(self, message):
        self.sent.append(message.content)

    async def send_text_message(self, lead, text, metadata={}, is_partial=True):
        self.sent.append(text)


class DummyRunTree:
    def __init__(self, *args, **kwargs):
        pass

    def add_metadata(self, *args, **kwargs):
        pass

    def add_tags(self, *args, **kwargs):
        pass

    def end(self, *args, **kwargs):
        pass

    def post(self, *args, **kwargs):
        pass


@pytest.fixture(autouse=True)
def no_langsmith(monkeypatch):
    import langsmith.run_trees

    monkeypatch.setattr(langsmith.run_trees, "RunTree", DummyRunTree)
    monkeypatch.setattr(mg, "tracing_context", lambda **kwargs: contextlib.nullcontext())


@pytest.fixture
def connector():
    return RecordingConnector()


def build(strategy_factory, connector, **router_kwargs):
    history, state = InMemoryHistoryProvider(), InMemoryStateProvider()
    payments = FakeAssistant("Payments", "Sends money", reply="How much do you want to pay?")
    balance = FakeAssistant("Balance", "Answers balances", reply="Your balance is 1,250 USD.")
    router = RouterAssistant([payments, balance], strategy_factory(payments, balance),
                             history_store=history, state_store=state, **router_kwargs)
    gateway = MessageGateway(assistant=router)
    gateway.register_connector(connector)
    return gateway, router, payments, balance


async def send(gateway, connector, text, mode=StreamMode.SENTENCE):
    lead = FakeLead(connector=connector)
    async for _ in gateway.process_message(message(text, lead), mode=mode):
        pass


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [StreamMode.SENTENCE, StreamMode.DIRECT, StreamMode.FULL])
async def test_gateway_delivers_the_selected_assistant_reply(connector, mode):
    gateway, router, payments, balance = build(
        lambda payments, balance: LogicRoutingStrategy(lambda text: balance if "balance" in text else payments),
        connector)

    await send(gateway, connector, "what is my balance?", mode)

    delivered = "".join(connector.sent)
    assert "Your balance" in delivered and "1,250 USD." in delivered
    assert balance.calls == [("new_message", "what is my balance?")] and payments.calls == []


@pytest.mark.asyncio
async def test_short_reply_stays_in_the_payment_flow_through_the_gateway(connector):
    def strategy(payments, balance):
        adapter = FakeDecisionAdapter(decision_result({"Payments": 0.2, "Balance": 0.8}, continuation=0.95))
        return CascadeRoutingStrategy([
            LogicRoutingStrategy(lambda text: payments if "pay" in text else None),
            DecisionModelRoutingStrategy(adapter),
            FallbackRoutingStrategy(payments),
        ])

    gateway, router, payments, balance = build(strategy, connector)

    await send(gateway, connector, "I want to pay my bill")
    await send(gateway, connector, "200")

    assert [c[1] for c in payments.calls] == ["I want to pay my bill", "200"]
    assert balance.calls == []
    assert (await router._state_store.get_store("session-1"))["active_agent"] == "Payments"


@pytest.mark.asyncio
async def test_router_client_commands_through_the_gateway(connector):
    gateway, router, payments, balance = build(lambda payments, balance: LogicRoutingStrategy(lambda: balance),
                                               connector)
    await send(gateway, connector, "hello")
    connector.sent.clear()

    await send(gateway, connector, "/route")

    assert connector.sent[0] == "Strategy: LogicRoutingStrategy"
    assert "* Balance: Answers balances" in connector.sent
