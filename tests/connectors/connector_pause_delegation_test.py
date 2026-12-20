import asyncio
import copy

import pytest

from cel.connectors.cli.cli_connector import CliConnector
from cel.connectors.livekit.livekit_connector import LiveKitConnector
from cel.connectors.telegram.telegram_connector import TelegramConnector
from cel.connectors.vapi.vapi_connector import VAPIConnector
from cel.connectors.whatsapp.whatsapp_connector import WhatsappConnector
from cel.gateway.message_gateway import MessageGateway
from cel.gateway.model.base_connector import BaseConnector

WHATSAPP_MESSAGE = {
    "object": "whatsapp_business_account",
    "entry": [
        {
            "id": "103048736088448",
            "changes": [
                {
                    "value": {
                        "messaging_product": "whatsapp",
                        "metadata": {
                            "display_phone_number": "15550463673",
                            "phone_number_id": "105602452496989"
                        },
                        "contacts": [
                            {"profile": {"name": "John Doe"}, "wa_id": "13566693XXXX"}
                        ],
                        "messages": [
                            {
                                "from": "13566693XXXX",
                                "id": "wamid.TEST==",
                                "timestamp": "1717847190",
                                "text": {"body": "hola"},
                                "type": "text"
                            }
                        ]
                    },
                    "field": "messages"
                }
            ]
        }
    ]
}

TELEGRAM_MESSAGE = {
    "update_id": 169216955,
    "message": {
        "message_id": 123,
        "from": {"id": 1320141991, "is_bot": False, "first_name": "John Doe"},
        "chat": {"id": 1320141991, "first_name": "John Doe", "type": "private"},
        "date": 1716850049,
        "text": "hola"
    }
}

VAPI_REQUEST = {
    "messages": [{"role": "user", "content": "hola"}],
    "stream": True,
    "call": {"id": "call-1"},
}

LIVEKIT_REQUEST = {"user_text": "hola", "session_id": "session-1"}


async def _drain(agen):
    return [item async for item in agen]


def deliver_whatsapp(conn):
    asyncio.run(conn._WhatsappConnector__process_message(copy.deepcopy(WHATSAPP_MESSAGE)))


def deliver_telegram(conn):
    asyncio.run(conn._TelegramConnector__process_message(copy.deepcopy(TELEGRAM_MESSAGE)))


def deliver_cli(conn):
    asyncio.run(conn._CliConnector__process_message("hola"))


def deliver_vapi(conn):
    asyncio.run(_drain(conn._VAPIConnector__process_stream(copy.deepcopy(VAPI_REQUEST))))


def deliver_livekit(conn):
    asyncio.run(_drain(conn._LiveKitConnector__process_stream(copy.deepcopy(LIVEKIT_REQUEST))))


def make_whatsapp(monkeypatch):
    conn = WhatsappConnector(token="token", phone_number_id="105602452496989")

    async def fake_mark_as_read(message_id):
        return {}

    monkeypatch.setattr(conn, "_WhatsappConnector__mark_as_read", fake_mark_as_read)
    return conn


CONNECTORS = {
    "whatsapp": (make_whatsapp, deliver_whatsapp),
    "telegram": (lambda mp: TelegramConnector(token="123456:TEST-token"), deliver_telegram),
    "cli": (lambda mp: CliConnector(), deliver_cli),
    "vapi": (lambda mp: VAPIConnector(), deliver_vapi),
    "livekit": (lambda mp: LiveKitConnector(), deliver_livekit),
}


class RejectingSpyMiddleware:
    """Counts the messages that reach the middleware chain, then stops processing
    so no assistant or outbound platform call is attempted."""

    def __init__(self):
        self.texts = []

    async def __call__(self, message, connector, assistant):
        self.texts.append(message.text)
        return False


@pytest.fixture(params=sorted(CONNECTORS))
def setup(request, monkeypatch):
    factory, deliver = CONNECTORS[request.param]
    conn = factory(monkeypatch)
    middleware = RejectingSpyMiddleware()
    gateway = MessageGateway(middlewares=[middleware])
    gateway.register_connector(conn)

    forwarded = []
    real_process_message = gateway.process_message

    def recording_process_message(message, *args, **kwargs):
        forwarded.append(message.text)
        return real_process_message(message, *args, **kwargs)

    monkeypatch.setattr(gateway, "process_message", recording_process_message)
    return conn, gateway, middleware, forwarded, lambda: deliver(conn)


@pytest.mark.parametrize("cls", [WhatsappConnector, TelegramConnector, CliConnector,
                                 VAPIConnector, LiveKitConnector])
def test_builtin_connectors_use_base_pause_hooks(cls):
    assert "pause" not in cls.__dict__
    assert "resume" not in cls.__dict__
    assert cls.pause is BaseConnector.pause
    assert cls.resume is BaseConnector.resume


def test_builtin_connectors_have_no_pause_state(setup):
    conn, gateway, *_ = setup
    assert not hasattr(conn, "paused")
    gateway.pause()
    assert not hasattr(conn, "paused")


def test_connector_forwards_to_gateway_while_paused(setup):
    conn, gateway, middleware, forwarded, deliver = setup
    gateway.pause()
    deliver()
    # The connector does not drop the message: it hands it to the gateway,
    # and the gateway stops it before any middleware runs.
    assert forwarded == ["hola"]
    assert middleware.texts == []


def test_connector_message_reaches_middlewares_after_resume(setup):
    conn, gateway, middleware, forwarded, deliver = setup
    gateway.pause()
    deliver()
    gateway.resume()
    deliver()
    assert forwarded == ["hola", "hola"]
    assert middleware.texts == ["hola"]


def test_pausing_connector_directly_does_not_drop_messages(setup):
    conn, gateway, middleware, forwarded, deliver = setup
    conn.pause()
    deliver()
    assert forwarded == ["hola"]
    assert middleware.texts == ["hola"]
