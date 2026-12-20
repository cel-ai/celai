import asyncio
import contextlib

import fakeredis
import pytest

import cel.gateway.message_gateway as mg
from cel.assistants.stream_content_chunk import StreamContentChunk
from cel.gateway.message_gateway import MessageGateway, StreamMode
from cel.gateway.model.base_connector import BaseConnector
from cel.gateway.model.conversation_lead import ConversationLead
from cel.gateway.model.message import Message
from cel.gateway.model.middleware import BaseMiddleware
from cel.gateway.session_lock import (
    BaseSessionLockProvider,
    InMemorySessionLockProvider,
    RedisSessionLockProvider,
)


class FakeConnector(BaseConnector):
    def __init__(self):
        self.sent = []

    def name(self):
        return "fake"

    def get_router(self):
        return None

    def set_gateway(self, gateway):
        pass

    async def send_typing_action(self, lead):
        pass

    async def send_message(self, message):
        self.sent.append(message.content)

    async def send_text_message(self, lead, text, metadata={}, is_partial=True):
        self.sent.append(text)


class Lead(ConversationLead):
    def __init__(self, session_id, connector=None, metadata=None):
        super().__init__(metadata=metadata, connector=connector)
        self.session_id = session_id

    def get_session_id(self):
        return self.session_id


class FakeMessage(Message):
    def is_voice_message(self):
        return False


class TracingAssistant:
    """Records start/end of every turn and the max overlap per session."""

    def __init__(self, events, delay=0.05, fail_on=None):
        self.events = events
        self.delay = delay
        self.fail_on = fail_on
        self.active = {}
        self.max_active = {}
        self.max_active_total = 0

    async def eval_client_command(self, command, args, message):
        return True

    async def process_client_command(self, lead, command, args):
        yield ""

    async def call_event(self, event_name, lead, message):
        return None

    async def new_message(self, message, local_state):
        sid = message.lead.get_session_id()
        self.active[sid] = self.active.get(sid, 0) + 1
        self.max_active[sid] = max(self.max_active.get(sid, 0), self.active[sid])
        self.max_active_total = max(self.max_active_total, sum(self.active.values()))
        self.events.append(("assistant_start", message.text))
        try:
            await asyncio.sleep(self.delay)
            if self.fail_on is not None and message.text == self.fail_on:
                raise RuntimeError("assistant failure")
            yield StreamContentChunk(content=f"reply to {message.text}", is_partial=False)
        finally:
            self.events.append(("assistant_end", message.text))
            self.active[sid] -= 1


class RecordingMiddleware(BaseMiddleware):
    def __init__(self, events):
        self.events = events

    async def incoming_message(self, message, connector, assistant):
        self.events.append(("middleware_in", message.text))
        return True

    async def outgoing_message(self, message, connector, assistant,
                               is_partial=False, is_summary=False, mode=None):
        return True


class RecordingLockProvider(BaseSessionLockProvider):
    def __init__(self, inner, events):
        self.inner = inner
        self.events = events
        self.keys = []

    async def acquire(self, lock_key):
        self.keys.append(lock_key)
        handle = await self.inner.acquire(lock_key)
        self.events.append(("lock_acquired", lock_key))
        return handle

    async def release(self, handle):
        self.events.append(("lock_released", handle.lock_key))
        return await self.inner.release(handle)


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


def make_redis_provider(client=None, **kwargs):
    kwargs.setdefault("retry_interval_s", 0.005)
    kwargs.setdefault("max_retry_interval_s", 0.01)
    return RedisSessionLockProvider(redis=client or fakeredis.aioredis.FakeRedis(), **kwargs)


PROVIDERS = {
    "in_memory": lambda **kw: InMemorySessionLockProvider(**kw),
    "redis": make_redis_provider,
}


def make_gateway(session_lock, events, delay=0.05, fail_on=None, **kwargs):
    connector = FakeConnector()
    assistant = TracingAssistant(events, delay=delay, fail_on=fail_on)
    gw = MessageGateway(assistant=assistant,
                        middlewares=[RecordingMiddleware(events)],
                        session_lock=session_lock,
                        **kwargs)
    gw.register_connector(connector)
    return gw, connector, assistant


def make_message(connector, session_id, text, metadata=None):
    return FakeMessage(lead=Lead(session_id, connector=connector, metadata=metadata), text=text)


async def consume(gateway, message, mode=StreamMode.FULL, capture_response=False):
    return [chunk async for chunk in gateway.process_message(
        message, mode=mode, capture_response=capture_response)]


# --- backward compatibility ---------------------------------------------------

def test_session_lock_is_disabled_by_default():
    gw = MessageGateway()
    assert gw.session_lock is None
    assert gw.session_lock_key_fn is None
    assert gw.include_partner_id is False


def test_session_lock_must_be_a_provider():
    with pytest.raises(AssertionError):
        MessageGateway(session_lock=object())


@pytest.mark.asyncio
async def test_without_session_lock_same_session_overlaps():
    events = []
    gw, connector, assistant = make_gateway(None, events)
    await asyncio.gather(*(consume(gw, make_message(connector, "s1", f"m{i}")) for i in range(3)))
    assert assistant.max_active["s1"] == 3


# --- serialization --------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("provider_name", PROVIDERS)
async def test_same_session_messages_run_sequentially(provider_name):
    events = []
    gw, connector, assistant = make_gateway(PROVIDERS[provider_name](), events)

    await asyncio.gather(*(consume(gw, make_message(connector, "s1", f"m{i}")) for i in range(4)))

    assert assistant.max_active["s1"] == 1
    turn_events = [e for e in events if e[0] in ("middleware_in", "assistant_start", "assistant_end")]
    # each message runs middleware -> assistant start -> assistant end before the next one starts
    for idx in range(0, len(turn_events), 3):
        text = turn_events[idx][1]
        assert turn_events[idx:idx + 3] == [("middleware_in", text),
                                            ("assistant_start", text),
                                            ("assistant_end", text)]
    assert sorted(connector.sent) == [f"reply to m{i}" for i in range(4)]


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_name", PROVIDERS)
async def test_different_sessions_run_concurrently(provider_name):
    events = []
    gw, connector, assistant = make_gateway(PROVIDERS[provider_name](), events, delay=0.1)

    loop = asyncio.get_running_loop()
    started = loop.time()
    await asyncio.gather(*(consume(gw, make_message(connector, f"s{i}", f"m{i}")) for i in range(4)))
    elapsed = loop.time() - started

    assert assistant.max_active_total == 4
    assert elapsed < 0.35  # sequential execution would take >= 0.4s


@pytest.mark.asyncio
async def test_same_session_serialized_across_gateways_sharing_redis():
    """Two gateways (pods) with their own Redis clients on the same server."""
    server = fakeredis.FakeServer()
    events = []
    gw_a, conn_a, assistant_a = make_gateway(
        make_redis_provider(fakeredis.aioredis.FakeRedis(server=server)), events)
    gw_b, conn_b, assistant_b = make_gateway(
        make_redis_provider(fakeredis.aioredis.FakeRedis(server=server)), events)
    assistant_b.active = assistant_a.active
    assistant_b.max_active = assistant_a.max_active

    await asyncio.gather(
        consume(gw_a, make_message(conn_a, "s1", "a1")),
        consume(gw_b, make_message(conn_b, "s1", "b1")),
        consume(gw_a, make_message(conn_a, "s1", "a2")),
        consume(gw_b, make_message(conn_b, "s1", "b2")),
    )
    assert assistant_a.max_active["s1"] == 1


# --- ordering relative to middlewares ---------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("provider_name", PROVIDERS)
async def test_lock_acquired_before_incoming_middlewares_and_released_after_delivery(provider_name):
    events = []
    provider = RecordingLockProvider(PROVIDERS[provider_name](), events)
    gw, connector, _ = make_gateway(provider, events)

    original_send = connector.send_message

    async def send_message(message):
        events.append(("delivered", message.content))
        await original_send(message)

    connector.send_message = send_message

    await consume(gw, make_message(connector, "s1", "hola"))

    names = [e[0] for e in events]
    assert names == ["lock_acquired", "middleware_in", "assistant_start",
                     "assistant_end", "delivered", "lock_released"]


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_name", PROVIDERS)
async def test_waiting_message_does_not_run_middlewares_or_assistant(provider_name):
    events = []
    provider = PROVIDERS[provider_name]()
    gw, connector, _ = make_gateway(provider, events)

    held = await provider.acquire("s1")
    task = asyncio.create_task(consume(gw, make_message(connector, "s1", "waiting")))
    await asyncio.sleep(0.1)
    assert events == []
    assert not task.done()

    await provider.release(held)
    await asyncio.wait_for(task, timeout=1)
    assert ("middleware_in", "waiting") in events
    assert connector.sent == ["reply to waiting"]


@pytest.mark.asyncio
async def test_paused_gateway_returns_without_waiting_for_lock():
    events = []
    provider = RecordingLockProvider(InMemorySessionLockProvider(acquire_timeout_s=None), events)
    gw, connector, _ = make_gateway(provider, events)
    held = await provider.inner.acquire("s1")
    gw.pause()

    result = await asyncio.wait_for(consume(gw, make_message(connector, "s1", "hola")), timeout=0.5)

    assert result == []
    assert provider.keys == []
    assert events == []
    await provider.inner.release(held)


# --- timeout and failures ---------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("provider_name", PROVIDERS)
async def test_lock_timeout_drops_message_without_raising(provider_name):
    events = []
    provider = PROVIDERS[provider_name](acquire_timeout_s=0.05)
    gw, connector, _ = make_gateway(provider, events)
    held = await provider.acquire("s1")

    result = await consume(gw, make_message(connector, "s1", "late"))

    assert result == []
    assert events == []
    assert connector.sent == []
    await provider.release(held)


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_name", PROVIDERS)
async def test_lock_released_when_assistant_fails(provider_name):
    events = []
    provider = PROVIDERS[provider_name](acquire_timeout_s=0.5)
    gw, connector, _ = make_gateway(provider, events, fail_on="bad")

    with pytest.raises(ValueError, match="Message Gateway Error"):
        await consume(gw, make_message(connector, "s1", "bad"))

    await consume(gw, make_message(connector, "s1", "good"))
    assert connector.sent == ["reply to good"]
    if isinstance(provider, InMemorySessionLockProvider):
        assert len(provider) == 0
    else:
        assert not await provider.redis.exists(provider.full_key("s1"))


@pytest.mark.asyncio
async def test_lock_held_while_capturing_response_and_released_on_close():
    events = []
    provider = InMemorySessionLockProvider(acquire_timeout_s=0.05)
    gw, connector, _ = make_gateway(provider, events, delay=0)

    gen = gw.process_message(make_message(connector, "s1", "hola"),
                             mode=StreamMode.DIRECT, capture_response=True)
    chunk = await gen.__anext__()
    assert chunk.content == "reply to hola"
    assert len(provider) == 1

    await gen.aclose()
    assert len(provider) == 0


@pytest.mark.asyncio
async def test_lock_key_fn_errors_are_reported_as_gateway_errors():
    events = []

    def broken(lead):
        raise KeyError("tenant")

    gw, connector, _ = make_gateway(InMemorySessionLockProvider(), events, session_lock_key_fn=broken)
    with pytest.raises(ValueError, match="Message Gateway Error"):
        await consume(gw, make_message(connector, "s1", "hola"))
    assert events == []


# --- granularity ---------------------------------------------------------------------

@pytest.mark.asyncio
async def test_default_key_is_session_id_with_provider_prefix():
    client = fakeredis.aioredis.FakeRedis()
    events = []
    provider = RecordingLockProvider(make_redis_provider(client), events)
    gw, connector, _ = make_gateway(provider, events)

    await consume(gw, make_message(connector, "chat-42", "hola", metadata={"partner_id": "p1"}))

    assert provider.keys == ["chat-42"]
    assert ("lock_acquired", "chat-42") in events
    assert ("lock_released", "cel:session_lock:chat-42") in events


@pytest.mark.asyncio
async def test_include_partner_id_scopes_lock_per_partner():
    events = []
    provider = RecordingLockProvider(InMemorySessionLockProvider(), events)
    gw, connector, assistant = make_gateway(provider, events, delay=0.1, include_partner_id=True)

    await asyncio.gather(
        consume(gw, make_message(connector, "chat-1", "a", metadata={"partner_id": "p1"})),
        consume(gw, make_message(connector, "chat-1", "b", metadata={"partner_id": "p2"})),
    )

    assert sorted(provider.keys) == ["p1:chat-1", "p2:chat-1"]
    # same session id, different partners: not serialized against each other
    assert assistant.max_active["chat-1"] == 2


@pytest.mark.asyncio
async def test_custom_lock_key_fn_controls_scope():
    events = []
    provider = RecordingLockProvider(InMemorySessionLockProvider(), events)
    gw, connector, assistant = make_gateway(
        provider, events,
        session_lock_key_fn=lambda lead: f"tenant:{lead.metadata['tenant']}")

    await asyncio.gather(
        consume(gw, make_message(connector, "chat-1", "a", metadata={"tenant": "t1"})),
        consume(gw, make_message(connector, "chat-2", "b", metadata={"tenant": "t1"})),
    )

    assert provider.keys == ["tenant:t1", "tenant:t1"]
    # different sessions of the same tenant are serialized by the custom key
    assert assistant.max_active_total == 1
    assert gw.get_session_lock_key(Lead("x", metadata={"tenant": "t7"})) == "tenant:t7"
