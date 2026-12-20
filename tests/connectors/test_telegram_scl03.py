"""SCL-03: TelegramConnector has no per-process user queues; the gateway session lock
serializes each chat, across pods with Redis."""
import asyncio
import contextlib

import fakeredis
import httpx
import pytest
from fastapi import FastAPI

import cel.gateway.message_gateway as mg
from cel.assistants.stream_content_chunk import StreamContentChunk
from cel.connectors.telegram.model.telegram_lead import TelegramLead
from cel.connectors.telegram.model.telegram_message import TelegramMessage
from cel.connectors.telegram.telegram_connector import TelegramConnector
from cel.gateway.message_gateway import MessageGateway, StreamMode
from cel.gateway.model.base_connector import BaseConnector
from cel.gateway.session_lock import InMemorySessionLockProvider, RedisSessionLockProvider

BOT_TOKEN = "123456:TEST-telegram-token"
WEBHOOK_TOKEN = "test-webhook-token"


class RecordingTelegramConnector(TelegramConnector):
    """Real connector logic, outbound calls recorded instead of hitting the Bot API."""

    def __init__(self, **kwargs):
        super().__init__(token=BOT_TOKEN, stream_mode=StreamMode.FULL, **kwargs)
        self.sent = []

    async def send_typing_action(self, lead):
        pass

    async def send_message(self, message):
        self.sent.append((message.lead.chat_id, message.content))

    async def send_text_message(self, lead, text, metadata={}, is_partial=True):
        self.sent.append((lead.chat_id, text))


class TracingAssistant:
    def __init__(self, delay=0.03):
        self.delay = delay
        self.active = {}
        self.max_active = {}
        self.max_active_total = 0
        self.started = []

    async def eval_client_command(self, command, args, message):
        return True

    async def call_event(self, event_name, lead, message):
        return None

    async def new_message(self, message, local_state):
        sid = message.lead.get_session_id()
        self.active[sid] = self.active.get(sid, 0) + 1
        self.max_active[sid] = max(self.max_active.get(sid, 0), self.active[sid])
        self.max_active_total = max(self.max_active_total, sum(self.active.values()))
        self.started.append(message.text)
        try:
            await asyncio.sleep(self.delay)
            yield StreamContentChunk(content=f"reply to {message.text}", is_partial=False)
        finally:
            self.active[sid] -= 1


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
def offline(monkeypatch):
    import langsmith.run_trees

    monkeypatch.setattr(langsmith.run_trees, "RunTree", DummyRunTree)
    monkeypatch.setattr(mg, "tracing_context", lambda **kwargs: contextlib.nullcontext())

    async def load_from_message(cls, message_dict, token, connector=None):
        msg = message_dict["message"]
        if msg.get("text") == "explode":
            raise RuntimeError("cannot load message")
        lead = TelegramLead.from_telegram_message(msg, connector=connector)
        return TelegramMessage(lead=lead, text=msg.get("text"), date=msg.get("date"))

    monkeypatch.setattr(TelegramMessage, "load_from_message", classmethod(load_from_message))
    BaseConnector._instances.clear()
    yield
    BaseConnector._instances.clear()


def update(chat_id, text, message_id=1):
    return {"message": {"message_id": message_id, "date": 1700000000, "text": text,
                        "chat": {"id": chat_id, "type": "private"},
                        "from": {"id": chat_id, "first_name": "Ana"}}}


def make_pod(assistant, session_lock=None, **kwargs):
    connector = RecordingTelegramConnector(**kwargs)
    gateway = MessageGateway(assistant=assistant, session_lock=session_lock)
    gateway.register_connector(connector)
    return connector, gateway


def redis_lock(server):
    return RedisSessionLockProvider(redis=fakeredis.aioredis.FakeRedis(server=server),
                                    retry_interval_s=0.002, max_retry_interval_s=0.005)


LOCKS = {
    "in_memory": lambda server: InMemorySessionLockProvider(),
    "redis": redis_lock,
}


class CountingLock(InMemorySessionLockProvider):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.acquired = []

    async def acquire(self, lock_key):
        self.acquired.append(lock_key)
        return await super().acquire(lock_key)


async def dispatch_all(connector, updates):
    await asyncio.gather(*(connector.dispatch_update(u) for u in updates))


def test_process_local_user_queues_are_gone():
    connector = RecordingTelegramConnector()
    assert not hasattr(connector, "user_queues")
    assert not hasattr(connector, "_TelegramConnector__enqueue_message")
    assert not hasattr(connector, "_TelegramConnector__process_user_queue")


@pytest.mark.asyncio
@pytest.mark.parametrize("lock_kind", sorted(LOCKS))
async def test_gateway_session_lock_serializes_a_chat(lock_kind):
    assistant = TracingAssistant()
    lock = LOCKS[lock_kind](fakeredis.FakeServer())
    connector, gateway = make_pod(assistant, session_lock=lock)
    fallback = CountingLock()
    connector._fallback_session_lock = fallback

    await dispatch_all(connector, [update(1, f"m{i}", i) for i in range(3)] + [update(2, "other")])

    session = TelegramLead(chat_id="1", connector=connector).get_session_id()
    assert assistant.max_active[session] == 1
    assert assistant.max_active_total == 2  # chats 1 and 2 still run concurrently
    assert sorted(connector.sent) == [("1", "reply to m0"), ("1", "reply to m1"), ("1", "reply to m2"),
                                      ("2", "reply to other")]
    assert fallback.acquired == []  # never double-locked


@pytest.mark.asyncio
async def test_gateway_lock_key_is_the_lead_session():
    assistant = TracingAssistant(delay=0)
    lock = CountingLock()
    connector, _ = make_pod(assistant, session_lock=lock)
    await dispatch_all(connector, [update(7, "hi")])
    assert lock.acquired == [f"{connector.name()}:7"]


@pytest.mark.asyncio
async def test_without_gateway_lock_the_fallback_keeps_single_pod_ordering():
    assistant = TracingAssistant()
    connector, gateway = make_pod(assistant)
    assert gateway.session_lock is None

    await dispatch_all(connector, [update(1, f"m{i}", i) for i in range(4)] + [update(2, "other")])

    session = TelegramLead(chat_id="1", connector=connector).get_session_id()
    assert assistant.max_active[session] == 1
    assert assistant.max_active_total == 2
    assert [text for chat, text in connector.sent if chat == "1"] == [f"reply to m{i}" for i in range(4)]
    assert len(connector._fallback_session_lock) == 0  # no per-chat state left behind


@pytest.mark.asyncio
async def test_a_failing_message_does_not_block_the_chat():
    assistant = TracingAssistant(delay=0)
    connector, _ = make_pod(assistant)
    await dispatch_all(connector, [update(1, "explode"), update(1, "after")])
    assert connector.sent == [("1", "reply to after")]


@pytest.mark.asyncio
async def test_two_pods_sharing_redis_serialize_the_same_chat():
    server = fakeredis.FakeServer()
    assistant = TracingAssistant()
    pod_a, _ = make_pod(assistant, session_lock=redis_lock(server))
    pod_b, _ = make_pod(assistant, session_lock=redis_lock(server))
    assert pod_a.name() == pod_b.name()  # same bot: same session ids on both pods

    tasks = [(pod_a if i % 2 == 0 else pod_b).dispatch_update(update(1, f"m{i}", i)) for i in range(6)]
    tasks.append(pod_b.dispatch_update(update(2, "other")))
    await asyncio.gather(*tasks)

    session = TelegramLead(chat_id="1", connector=pod_a).get_session_id()
    assert assistant.max_active[session] == 1
    assert assistant.max_active_total == 2
    assert len(pod_a.sent) + len(pod_b.sent) == 7
    assert await fakeredis.aioredis.FakeRedis(server=server).keys("*") == []  # every lock released


@pytest.mark.asyncio
async def test_unsupported_updates_are_rejected_before_dispatch():
    connector = RecordingTelegramConnector()
    with pytest.raises(Exception, match="Edited messages"):
        connector.dispatch_update({"edited_message": {}})
    with pytest.raises(Exception, match="no message"):
        connector.dispatch_update({"callback_query": {}})
    assert connector._tasks == set()


@pytest.mark.asyncio
async def test_webhook_checks_the_token_and_dispatches_in_background(monkeypatch):
    connector = RecordingTelegramConnector(security_token=WEBHOOK_TOKEN)
    handled = []

    async def handle(payload):
        handled.append(payload["message"]["text"])

    monkeypatch.setattr(connector, "_handle_update", handle)
    app = FastAPI()
    app.include_router(connector.get_router())

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as http:
        wrong = await http.post("/telegram/webhook/not-the-token", json=update(1, "x"))
        assert wrong.status_code == 401

        ok = await http.post(f"/telegram/webhook/{WEBHOOK_TOKEN}", json=update(1, "hello"))
        assert ok.status_code == 200 and ok.json() == {"status": "ok"}

        edited = await http.post(f"/telegram/webhook/{WEBHOOK_TOKEN}", json={"edited_message": {}})
        assert edited.status_code == 200 and edited.json()["status"] == "error"

    await asyncio.gather(*list(connector._tasks))
    assert handled == ["hello"]


def test_security_token_is_configurable_and_random_by_default():
    assert RecordingTelegramConnector(security_token=WEBHOOK_TOKEN).security_token == WEBHOOK_TOKEN
    assert RecordingTelegramConnector().security_token != RecordingTelegramConnector().security_token
