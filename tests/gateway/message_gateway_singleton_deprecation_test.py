"""SCL-03: the MessageGateway singleton is deprecated (removal in 0.9.0) but keeps working."""
import warnings

import pytest

from cel.assistants.context import Context
from cel.gateway.message_gateway import MessageGateway, SINGLETON_REMOVAL_VERSION
from cel.gateway.model.base_connector import BaseConnector
from cel.gateway.model.conversation_lead import ConversationLead
from cel.gateway.model.middleware import BaseMiddleware


class RecordingConnector(BaseConnector):
    def __init__(self):
        self.sent = []
        self.gateway = None

    def name(self):
        return "singleton-test"

    def get_router(self):
        return None

    def set_gateway(self, gateway):
        self.gateway = gateway

    async def send_message(self, message):
        self.sent.append(message.content)


class RecordingMiddleware(BaseMiddleware):
    def __init__(self):
        self.outgoing = []

    async def incoming_message(self, message, connector, assistant):
        return True

    async def outgoing_message(self, message, connector, assistant,
                               is_partial=False, is_summary=False, mode=None):
        self.outgoing.append(message.content)
        return True


class HistoryAssistant:
    def __init__(self):
        self.history = []

    async def append_message_to_history(self, lead, text):
        self.history.append(text)


@pytest.fixture(autouse=True)
def reset_singleton(monkeypatch):
    monkeypatch.setattr(MessageGateway, "_singleton", None)
    BaseConnector._instances.clear()
    yield
    BaseConnector._instances.clear()


def _deprecations(caught):
    return [w for w in caught
            if issubclass(w.category, DeprecationWarning) and "MessageGateway" in str(w.message)]


def test_removal_version_is_0_9_0():
    assert SINGLETON_REMOVAL_VERSION == "0.9.0"


def test_creating_a_gateway_emits_no_deprecation_warning():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        MessageGateway()
    assert _deprecations(caught) == []


def test_instance_still_returns_the_last_gateway_and_warns():
    MessageGateway()
    latest = MessageGateway()

    with pytest.warns(DeprecationWarning, match=r"MessageGateway\.instance\(\).*0\.9\.0") as record:
        assert MessageGateway.instance() is latest
    # stacklevel points at the caller, not at cel internals.
    assert record[0].filename == __file__


def test_instance_without_gateway_still_raises():
    with pytest.warns(DeprecationWarning):
        with pytest.raises(Exception, match="MessageGateway not initialized"):
            MessageGateway.instance()


def test_class_level_instance_attribute_read_warns():
    gateway = MessageGateway()
    with pytest.warns(DeprecationWarning, match=r"MessageGateway\._instance.*0\.9\.0") as record:
        assert MessageGateway._instance is gateway
    assert record[0].filename == __file__


def test_class_level_instance_attribute_write_warns_and_is_honoured():
    MessageGateway()
    other = MessageGateway()
    MessageGateway._singleton = None

    with pytest.warns(DeprecationWarning, match=r"MessageGateway\._instance"):
        MessageGateway._instance = other
    assert MessageGateway._singleton is other


def test_instance_level_attribute_access_warns():
    gateway = MessageGateway()
    with pytest.warns(DeprecationWarning, match=r"MessageGateway\._instance"):
        assert gateway._instance is gateway
    with pytest.warns(DeprecationWarning, match=r"MessageGateway\._instance"):
        gateway._instance = None
    assert MessageGateway._singleton is None


def test_subclass_instances_are_returned_by_the_deprecated_accessor():
    class CustomGateway(MessageGateway):
        pass

    gateway = CustomGateway()
    with pytest.warns(DeprecationWarning):
        assert MessageGateway.instance() is gateway
    with pytest.warns(DeprecationWarning):
        assert CustomGateway._instance is gateway


@pytest.mark.asyncio
async def test_static_send_text_message_does_not_use_the_singleton():
    connector = RecordingConnector()
    lead = ConversationLead(connector=connector)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        await MessageGateway.send_text_message(lead, "hello")

    assert connector.sent == ["hello"]
    assert _deprecations(caught) == []


@pytest.mark.asyncio
async def test_context_uses_the_connector_gateway_without_deprecation():
    middleware = RecordingMiddleware()
    gateway = MessageGateway(middlewares=[middleware])
    connector = RecordingConnector()
    gateway.register_connector(connector)
    # A second gateway must not steal the message: the old singleton would pick it.
    MessageGateway(middlewares=[RecordingMiddleware()])

    assistant = HistoryAssistant()
    lead = ConversationLead(connector=connector)
    ctx = Context(lead=lead, connector=connector, assistant=assistant)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        await ctx.send_text_message("hi there")

    assert _deprecations(caught) == []
    assert middleware.outgoing == ["hi there"]
    assert connector.sent == ["hi there"]
    assert assistant.history == ["hi there"]


@pytest.mark.asyncio
async def test_context_falls_back_to_the_deprecated_singleton():
    middleware = RecordingMiddleware()
    MessageGateway(middlewares=[middleware])
    connector = RecordingConnector()  # never registered: connector.gateway is None

    ctx = Context(lead=ConversationLead(connector=connector), connector=connector,
                  assistant=HistoryAssistant())

    with pytest.warns(DeprecationWarning, match=r"MessageGateway\.instance\(\)"):
        await ctx.send_text_message("fallback")

    assert middleware.outgoing == ["fallback"]
    assert connector.sent == ["fallback"]
