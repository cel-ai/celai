import asyncio
import copy

import pytest

from cel.connectors.whatsapp.whatsapp_connector import WhatsappConnector

SAMPLE_MESSAGE = {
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


class FakeGateway:
    def __init__(self):
        self.messages = []

    async def process_message(self, message, mode=None):
        self.messages.append(message)
        if False:
            yield


@pytest.fixture
def gateway():
    return FakeGateway()


@pytest.fixture
def connector(gateway, monkeypatch):
    conn = WhatsappConnector(token="token", phone_number_id="105602452496989")
    conn.gateway = gateway
    conn.read_marks = []

    async def fake_mark_as_read(message_id):
        conn.read_marks.append(message_id)
        return {}

    monkeypatch.setattr(conn, "_WhatsappConnector__mark_as_read", fake_mark_as_read)
    return conn


def deliver(connector):
    asyncio.run(connector._WhatsappConnector__process_message(copy.deepcopy(SAMPLE_MESSAGE)))


def test_connector_starts_unpaused():
    conn = WhatsappConnector(token="token", phone_number_id="105602452496989")
    assert conn.paused is False


def test_messages_are_dispatched_when_not_paused(connector, gateway):
    deliver(connector)
    assert len(gateway.messages) == 1
    assert gateway.messages[0].text == "hola"


def test_messages_are_ignored_while_paused(connector, gateway):
    connector.pause()
    assert connector.paused is True
    deliver(connector)
    assert gateway.messages == []
    assert connector.read_marks == []


def test_messages_flow_again_after_resume(connector, gateway):
    connector.pause()
    deliver(connector)
    connector.resume()
    assert connector.paused is False
    deliver(connector)
    assert len(gateway.messages) == 1
    assert connector.read_marks == ["wamid.TEST=="]
