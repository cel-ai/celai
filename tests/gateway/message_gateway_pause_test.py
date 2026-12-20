import asyncio
import contextlib

import pytest
from fastapi.testclient import TestClient

import cel.gateway.message_gateway as mg
from cel.assistants.stream_content_chunk import StreamContentChunk
from cel.gateway.message_gateway import MessageGateway, StreamMode
from cel.gateway.model.base_connector import BaseConnector
from cel.gateway.model.conversation_lead import ConversationLead
from cel.gateway.model.message import Message
from cel.gateway.model.middleware import BaseMiddleware

API_KEY = "s3cr3t"


class FakeConnector(BaseConnector):
    """Records everything the gateway sends back to the user. Does not override
    pause()/resume(), so it relies on the BaseConnector no-op hooks."""

    def __init__(self):
        self.sent = []
        self.typing = 0
        self.gateway = None

    def name(self):
        return "fake"

    def get_router(self):
        return None

    def set_gateway(self, gateway):
        self.gateway = gateway

    async def send_typing_action(self, lead):
        self.typing += 1

    async def send_message(self, message):
        self.sent.append(message.content)

    async def send_text_message(self, lead, text, metadata={}, is_partial=True):
        self.sent.append(text)


class FakeMessage(Message):
    def is_voice_message(self):
        return False


class SpyAssistant:
    def __init__(self, reply="Hello there."):
        self.reply = reply
        self.calls = []

    async def eval_client_command(self, command, args, message):
        self.calls.append(("eval_client_command", command))
        return True

    async def process_client_command(self, lead, command, args):
        self.calls.append(("process_client_command", command))
        yield f"command {command} done"

    async def call_event(self, event_name, lead, message):
        self.calls.append(("call_event", event_name))
        return None

    async def new_message(self, message, local_state):
        self.calls.append(("new_message", message.text))
        yield StreamContentChunk(content=self.reply, is_partial=False)


class SpyMiddleware(BaseMiddleware):
    def __init__(self):
        self.incoming = []
        self.outgoing = []

    async def incoming_message(self, message, connector, assistant):
        self.incoming.append(message.text)
        return True

    async def outgoing_message(self, message, connector, assistant,
                               is_partial=False, is_summary=False, mode=None):
        self.outgoing.append(message.content)
        return True


class SpyCallableMiddleware:
    def __init__(self):
        self.calls = 0

    async def __call__(self, message, connector, assistant):
        self.calls += 1
        return True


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
    return FakeConnector()


@pytest.fixture
def assistant():
    return SpyAssistant()


@pytest.fixture
def middleware():
    return SpyMiddleware()


@pytest.fixture
def callable_middleware():
    return SpyCallableMiddleware()


@pytest.fixture
def gateway(connector, assistant, middleware, callable_middleware):
    gw = MessageGateway(assistant=assistant,
                        middlewares=[middleware, callable_middleware],
                        gateway_api_key=API_KEY)
    gw.register_connector(connector)
    return gw


def make_message(connector, text="hola"):
    return FakeMessage(lead=ConversationLead(connector=connector), text=text)


def run(gateway, message, mode=StreamMode.FULL, capture_response=False):
    async def consume():
        return [chunk async for chunk in gateway.process_message(
            message, mode=mode, capture_response=capture_response)]
    return asyncio.run(consume())


def assert_nothing_ran(connector, assistant, middleware, callable_middleware):
    assert middleware.incoming == []
    assert middleware.outgoing == []
    assert callable_middleware.calls == 0
    assert assistant.calls == []
    assert connector.typing == 0
    assert connector.sent == []


# --- gateway state ----------------------------------------------------------

def test_gateway_starts_unpaused(gateway):
    assert gateway.paused is False


def test_pause_and_resume_toggle_state(gateway):
    gateway.pause()
    assert gateway.paused is True
    gateway.resume()
    assert gateway.paused is False


def test_base_connector_pause_and_resume_are_noops(connector):
    assert connector.pause() is None
    assert connector.resume() is None


def test_pause_still_notifies_connector_hooks(gateway):
    class HookConnector(FakeConnector):
        def __init__(self):
            super().__init__()
            self.events = []

        def pause(self):
            self.events.append("pause")

        def resume(self):
            self.events.append("resume")

    hooked = HookConnector()
    gateway.register_connector(hooked)
    gateway.pause()
    gateway.resume()
    assert hooked.events == ["pause", "resume"]


# --- processing while paused / resumed --------------------------------------

@pytest.mark.parametrize("mode", [StreamMode.SENTENCE, StreamMode.DIRECT, StreamMode.FULL])
@pytest.mark.parametrize("capture_response", [False, True])
def test_paused_gateway_drops_message_before_middlewares(
        gateway, connector, assistant, middleware, callable_middleware, mode, capture_response):
    gateway.pause()
    chunks = run(gateway, make_message(connector), mode=mode, capture_response=capture_response)

    assert chunks == []
    assert_nothing_ran(connector, assistant, middleware, callable_middleware)


def test_paused_gateway_ignores_client_commands(
        gateway, connector, assistant, middleware, callable_middleware):
    gateway.pause()
    run(gateway, make_message(connector, text="/reset now"))
    assert_nothing_ran(connector, assistant, middleware, callable_middleware)


def test_paused_gateway_without_assistant_sends_nothing(connector, middleware):
    gw = MessageGateway(middlewares=[middleware])
    gw.register_connector(connector)
    gw.pause()
    run(gw, make_message(connector))
    assert middleware.incoming == []
    assert connector.sent == []


def test_resumed_gateway_processes_messages_end_to_end(
        gateway, connector, assistant, middleware, callable_middleware):
    gateway.pause()
    run(gateway, make_message(connector, text="dropped"))
    gateway.resume()
    run(gateway, make_message(connector, text="hola"))

    assert middleware.incoming == ["hola"]
    assert callable_middleware.calls == 1
    assert assistant.calls == [("call_event", "message"), ("new_message", "hola")]
    assert middleware.outgoing == ["Hello there."]
    assert connector.sent == ["Hello there."]
    assert connector.typing > 0


def test_resumed_gateway_runs_client_commands(gateway, connector, assistant, middleware):
    gateway.pause()
    gateway.resume()
    run(gateway, make_message(connector, text="/reset now"))
    assert middleware.incoming == ["/reset now"]
    assert ("eval_client_command", "reset") in assistant.calls


def test_resumed_gateway_yields_captured_chunks(gateway, connector):
    gateway.pause()
    gateway.resume()
    chunks = run(gateway, make_message(connector), mode=StreamMode.DIRECT, capture_response=True)
    assert [c.content for c in chunks] == ["Hello there."]


# --- HTTP admin routes ------------------------------------------------------

def test_post_pause_route_pauses_gateway_processing(
        gateway, connector, assistant, middleware, callable_middleware):
    client = TestClient(gateway.app)
    response = client.post("/gateway/pause", headers={"x-api-key": API_KEY})
    assert response.status_code == 200
    assert gateway.paused is True

    run(gateway, make_message(connector))
    assert_nothing_ran(connector, assistant, middleware, callable_middleware)


def test_post_resume_route_resumes_gateway_processing(gateway, connector, assistant, middleware):
    client = TestClient(gateway.app)
    client.post("/gateway/pause", headers={"x-api-key": API_KEY})
    response = client.post("/gateway/resume", headers={"x-api-key": API_KEY})
    assert response.status_code == 200
    assert gateway.paused is False

    run(gateway, make_message(connector))
    assert middleware.incoming == ["hola"]
    assert connector.sent == ["Hello there."]


@pytest.mark.parametrize("path", ["/gateway/pause", "/gateway/resume"])
def test_admin_routes_reject_get(gateway, path):
    client = TestClient(gateway.app)
    assert client.get(path, headers={"x-api-key": API_KEY}).status_code == 405
    assert gateway.paused is False


@pytest.mark.parametrize("headers", [{}, {"x-api-key": "wrong"}])
def test_pause_route_requires_valid_key(gateway, headers):
    client = TestClient(gateway.app)
    assert client.post("/gateway/pause", headers=headers).status_code == 401
    assert gateway.paused is False


def test_resume_route_requires_valid_key(gateway):
    gateway.pause()
    client = TestClient(gateway.app)
    assert client.post("/gateway/resume", headers={"x-api-key": "wrong"}).status_code == 401
    assert gateway.paused is True


def test_pause_route_checks_key_with_compare_digest(monkeypatch, gateway):
    calls = []
    real = mg.hmac.compare_digest

    def spy(a, b):
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(mg.hmac, "compare_digest", spy)
    client = TestClient(gateway.app)
    assert client.post("/gateway/pause", headers={"x-api-key": API_KEY}).status_code == 200
    assert calls == [(API_KEY.encode(), API_KEY.encode())]


@pytest.mark.parametrize("api_key", [None, ""])
@pytest.mark.parametrize("path", ["/gateway/pause", "/gateway/resume"])
def test_admin_routes_not_exposed_without_api_key(api_key, path):
    gw = MessageGateway(gateway_api_key=api_key)
    client = TestClient(gw.app)
    assert client.post(path).status_code == 404
    assert gw.paused is False
