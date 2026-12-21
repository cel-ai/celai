"""WhatsApp Cloud API typing indicator: payload, refresh loop, cancellation and resilience."""
import asyncio

import aiohttp
import pytest
from loguru import logger

from cel.connectors.whatsapp import WhatsappConnector, WhatsappLead
from cel.connectors.whatsapp.whatsapp_connector import (
    DEFAULT_TYPING_REFRESH_INTERVAL,
    READ_STATUS_TIMEOUT,
)
from cel.testing import MetaEnvelopeBuilder

# Test-only values, not real credentials.
ACCESS_TOKEN = "test-access-token"
PHONE_NUMBER_ID = "100000000000001"
WAMID = "wamid.TEST_INCOMING_MESSAGE"
INTERVAL = 0.02

TYPING_PAYLOAD = {
    "messaging_product": "whatsapp",
    "status": "read",
    "message_id": WAMID,
    "typing_indicator": {"type": "text"},
}


class FakeResponse:
    def __init__(self, status):
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class FailingRequest:
    def __init__(self, error):
        self.error = error

    async def __aenter__(self):
        raise self.error

    async def __aexit__(self, *args):
        return False


class RecordingSession:
    """Stands in for the connector's pooled aiohttp session."""

    closed = False

    def __init__(self, status=200, error=None):
        self.status = status
        self.error = error
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        if self.error is not None:
            return FailingRequest(self.error)
        return FakeResponse(self.status)

    @property
    def payloads(self):
        return [call["json"] for call in self.calls]


class FakeGateway:
    """Records messages; `work` runs while the message is being processed."""

    def __init__(self, work=None):
        self.work = work
        self.messages = []

    async def process_message(self, message, mode=None):
        self.messages.append(message)
        if self.work is not None:
            await self.work()
        yield "done"


async def wait_until(predicate, timeout=2.0):
    async def poll():
        while not predicate():
            await asyncio.sleep(0.001)
    await asyncio.wait_for(poll(), timeout)


def make_connector(session=None, gateway=None, **kwargs):
    kwargs.setdefault("typing_refresh_interval", INTERVAL)
    connector = WhatsappConnector(token=ACCESS_TOKEN, phone_number_id=PHONE_NUMBER_ID, **kwargs)
    connector._session = session or RecordingSession()
    connector.gateway = gateway
    return connector


def track_refresh_tasks(connector):
    tasks = []
    start = connector._start_typing_refresh

    def tracking_start(message_id):
        task = start(message_id)
        tasks.append(task)
        return task

    connector._start_typing_refresh = tracking_start
    return tasks


def text_envelope(wamid=WAMID):
    return MetaEnvelopeBuilder(phone_number_id=PHONE_NUMBER_ID).text("hola", wamid=wamid)


async def process(connector, data=None):
    await connector._WhatsappConnector__process_message(data or text_envelope())


@pytest.fixture
def logs():
    records = []
    handler_id = logger.add(lambda message: records.append(message.record), level="DEBUG")
    yield records
    logger.remove(handler_id)


# Configuration -------------------------------------------------------------

def test_defaults_enable_typing_with_twenty_second_refresh():
    connector = WhatsappConnector(token=ACCESS_TOKEN, phone_number_id=PHONE_NUMBER_ID)
    assert connector.enable_typing_indicator is True
    assert connector.typing_refresh_interval == DEFAULT_TYPING_REFRESH_INTERVAL == 20.0


@pytest.mark.parametrize("interval", [0, -1, -0.5, float("nan")])
def test_non_positive_refresh_interval_is_rejected_when_enabled(interval):
    with pytest.raises(ValueError, match="typing_refresh_interval"):
        WhatsappConnector(token=ACCESS_TOKEN, phone_number_id=PHONE_NUMBER_ID,
                          typing_refresh_interval=interval)


def test_refresh_interval_is_not_validated_when_disabled():
    connector = WhatsappConnector(token=ACCESS_TOKEN, phone_number_id=PHONE_NUMBER_ID,
                                  enable_typing_indicator=False, typing_refresh_interval=0)
    assert connector.enable_typing_indicator is False


# Payload -------------------------------------------------------------------

@pytest.mark.asyncio
async def test_send_typing_indicator_posts_meta_payload_on_pooled_session():
    session = RecordingSession()
    connector = make_connector(session)

    assert await connector.send_typing_indicator(WAMID) is True

    [call] = session.calls
    assert call["url"] == f"https://graph.facebook.com/v25.0/{PHONE_NUMBER_ID}/messages"
    assert call["json"] == TYPING_PAYLOAD
    assert call["headers"] == {"Content-Type": "application/json",
                               "Authorization": f"Bearer {ACCESS_TOKEN}"}
    assert call["timeout"] is READ_STATUS_TIMEOUT
    assert connector._session is session


@pytest.mark.asyncio
async def test_send_typing_indicator_uses_configured_base_url():
    session = RecordingSession()
    connector = make_connector(session, base_url="http://127.0.0.1:9/v99.0/")

    await connector.send_typing_indicator(WAMID)

    assert session.calls[0]["url"] == f"http://127.0.0.1:9/v99.0/{PHONE_NUMBER_ID}/messages"


@pytest.mark.asyncio
async def test_send_typing_indicator_works_when_disabled_for_explicit_calls():
    session = RecordingSession()
    connector = make_connector(session, enable_typing_indicator=False)

    assert await connector.send_typing_indicator(WAMID) is True
    assert session.payloads == [TYPING_PAYLOAD]


# Processing lifecycle ------------------------------------------------------

@pytest.mark.asyncio
async def test_typing_indicator_is_sent_once_before_processing_starts():
    session = RecordingSession()
    calls_at_start = []

    async def work():
        calls_at_start.append(len(session.calls))

    gateway = FakeGateway(work)
    connector = make_connector(session, gateway, typing_refresh_interval=60)

    await process(connector)

    assert [m.id for m in gateway.messages] == [WAMID]
    assert calls_at_start == [1]
    # The typing indicator doubles as the read receipt: no separate read-only call.
    assert session.payloads == [TYPING_PAYLOAD]


@pytest.mark.asyncio
async def test_typing_indicator_refreshes_during_long_processing():
    session = RecordingSession()
    gateway = FakeGateway(lambda: wait_until(lambda: len(session.calls) >= 4))
    connector = make_connector(session, gateway)

    await process(connector)

    assert len(session.calls) >= 4
    assert all(payload == TYPING_PAYLOAD for payload in session.payloads)

    sent = len(session.calls)
    await asyncio.sleep(INTERVAL * 5)
    assert len(session.calls) == sent, "refresh must stop once processing finishes"


@pytest.mark.asyncio
async def test_refresh_waits_one_interval_before_the_first_refresh():
    session = RecordingSession()
    gateway = FakeGateway(lambda: asyncio.sleep(INTERVAL / 4))
    connector = make_connector(session, gateway)

    await process(connector)

    assert len(session.calls) == 1


@pytest.mark.asyncio
async def test_refresh_task_is_cancelled_and_awaited_on_normal_completion():
    session = RecordingSession()
    gateway = FakeGateway(lambda: wait_until(lambda: len(session.calls) >= 2))
    connector = make_connector(session, gateway)
    tasks = track_refresh_tasks(connector)

    await process(connector)

    [task] = tasks
    assert task.done() and task.cancelled()


@pytest.mark.asyncio
async def test_refresh_task_is_cancelled_when_processing_raises():
    session = RecordingSession()

    async def work():
        await wait_until(lambda: len(session.calls) >= 2)
        raise RuntimeError("assistant failed")

    connector = make_connector(session, FakeGateway(work))
    tasks = track_refresh_tasks(connector)

    with pytest.raises(RuntimeError, match="assistant failed"):
        await process(connector)

    [task] = tasks
    assert task.done() and task.cancelled()
    sent = len(session.calls)
    await asyncio.sleep(INTERVAL * 5)
    assert len(session.calls) == sent


@pytest.mark.asyncio
async def test_cancelling_the_turn_cancels_refresh_and_propagates():
    session = RecordingSession()
    started = asyncio.Event()

    async def work():
        started.set()
        await asyncio.sleep(60)

    connector = make_connector(session, FakeGateway(work))
    tasks = track_refresh_tasks(connector)

    turn = asyncio.create_task(process(connector))
    await started.wait()
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn

    [task] = tasks
    assert task.done() and task.cancelled()


@pytest.mark.asyncio
async def test_concurrent_turns_refresh_their_own_message():
    session = RecordingSession()
    wamids = ["wamid.FIRST", "wamid.SECOND"]

    def refreshed(wamid):
        return sum(p["message_id"] == wamid for p in session.payloads)

    gateway = FakeGateway(lambda: wait_until(lambda: all(refreshed(w) >= 2 for w in wamids)))
    connector = make_connector(session, gateway)

    await asyncio.gather(*(process(connector, text_envelope(w)) for w in wamids))

    assert {p["message_id"] for p in session.payloads} == set(wamids)


# Best effort ---------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 401, 403, 429, 500, 503])
async def test_cloud_api_errors_do_not_break_processing(status, logs):
    session = RecordingSession(status=status)
    gateway = FakeGateway(lambda: wait_until(lambda: len(session.calls) >= 3))
    connector = make_connector(session, gateway)

    await process(connector)

    assert [m.id for m in gateway.messages] == [WAMID]
    assert len(session.calls) >= 3, "refresh keeps trying after a rejected request"
    warnings = [r["message"] for r in logs if r["level"].name == "WARNING"]
    assert f"WhatsApp typing indicator rejected by Cloud API: HTTP {status}" in warnings


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [
    aiohttp.ClientConnectionError("connection refused"),
    aiohttp.ServerDisconnectedError(),
    asyncio.TimeoutError(),
    OSError("network unreachable"),
], ids=["client_connection", "server_disconnected", "timeout", "os_error"])
async def test_network_errors_do_not_break_processing(error, logs):
    session = RecordingSession(error=error)
    gateway = FakeGateway(lambda: wait_until(lambda: len(session.calls) >= 3))
    connector = make_connector(session, gateway)

    await process(connector)

    assert [m.id for m in gateway.messages] == [WAMID]
    assert await connector.send_typing_indicator(WAMID) is False
    warnings = [r["message"] for r in logs if r["level"].name == "WARNING"]
    assert f"WhatsApp typing indicator failed: {type(error).__name__}" in warnings


@pytest.mark.asyncio
async def test_session_creation_failure_does_not_raise():
    connector = make_connector()

    async def broken_session():
        raise RuntimeError("cannot create session")

    connector._get_session = broken_session

    assert await connector.send_typing_indicator(WAMID) is False


@pytest.mark.asyncio
async def test_failure_logs_never_expose_token_or_message_id(logs):
    session = RecordingSession(error=aiohttp.ClientConnectionError(f"Bearer {ACCESS_TOKEN} {WAMID}"))
    connector = make_connector(session)

    await connector.send_typing_indicator(WAMID)
    session.error, session.status = None, 401
    await connector.send_typing_indicator(WAMID)

    logged = " ".join(r["message"] for r in logs)
    assert ACCESS_TOKEN not in logged
    assert WAMID not in logged


# Disabled and missing wamid --------------------------------------------------

@pytest.mark.asyncio
async def test_disabled_mode_sends_no_typing_requests():
    session = RecordingSession()
    gateway = FakeGateway(lambda: asyncio.sleep(INTERVAL * 5))
    connector = make_connector(session, gateway, enable_typing_indicator=False)
    tasks = track_refresh_tasks(connector)

    await process(connector)

    assert [m.id for m in gateway.messages] == [WAMID]
    assert tasks == [None], "no background task is spawned"
    assert session.payloads == [{"messaging_product": "whatsapp", "status": "read", "message_id": WAMID}]


@pytest.mark.asyncio
async def test_missing_wamid_skips_typing_indicator():
    data = text_envelope()
    del data["entry"][0]["changes"][0]["value"]["messages"][0]["id"]
    session = RecordingSession()
    gateway = FakeGateway(lambda: asyncio.sleep(INTERVAL * 5))
    connector = make_connector(session, gateway)
    tasks = track_refresh_tasks(connector)

    await process(connector, data)

    assert len(gateway.messages) == 1 and gateway.messages[0].id is None
    assert tasks == [None]
    assert session.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("message_id", [None, ""])
async def test_send_typing_indicator_without_message_id_is_a_no_op(message_id):
    session = RecordingSession()
    connector = make_connector(session)

    assert await connector.send_typing_indicator(message_id) is False
    assert session.calls == []


@pytest.mark.asyncio
async def test_no_gateway_marks_as_read_without_spawning_refresh():
    session = RecordingSession()
    connector = make_connector(session)
    tasks = track_refresh_tasks(connector)

    await process(connector)

    assert tasks == []
    assert session.payloads == [TYPING_PAYLOAD]


@pytest.mark.asyncio
async def test_send_typing_action_is_a_silent_no_op(logs):
    session = RecordingSession()
    connector = make_connector(session)

    await connector.send_typing_action(WhatsappLead(phone="15550001111", connector=connector))

    assert session.calls == []
    assert not [r for r in logs if r["level"].name == "WARNING"]
