"""Real HTTP webhook -> WhatsappConnector -> MessageGateway -> fake Graph API.

The autouse ``no_external_network`` fixture fails any test that resolves or
connects to a non-loopback host, so these runs prove nothing reaches Meta.
"""
import pytest

from cel.connectors.whatsapp import WhatsappConnector
from cel.connectors.whatsapp.constants import BASE_URL
from cel.connectors.whatsapp.model.media_utils import download_media
from cel.gateway.model.attachment import MessageAttachmentType
from cel.testing import (
    DEFAULT_PHONE_NUMBER_ID,
    DEFAULT_WA_ID,
    ROUTE_MEDIA_INFO,
    ROUTE_MESSAGES,
    WebhookDriver,
    new_wamid,
)
from tests.testing.support import ACCESS_TOKEN, APP_SECRET


def test_base_url_defaults_to_meta_graph_api():
    connector = WhatsappConnector(token="t", phone_number_id="42")
    assert connector.base_url == BASE_URL == "https://graph.facebook.com/v25.0"
    assert connector.url == "https://graph.facebook.com/v25.0/42/messages"


def test_base_url_is_configurable():
    connector = WhatsappConnector(token="t", phone_number_id="42", base_url="http://127.0.0.1:9/v1/")
    assert connector.base_url == "http://127.0.0.1:9/v1"
    assert connector.url == "http://127.0.0.1:9/v1/42/messages"


@pytest.mark.asyncio
async def test_signed_text_webhook_round_trip(graph, replica):
    wamid = new_wamid()
    async with WebhookDriver(replica.app, APP_SECRET) as driver:
        result = await driver.send_text("hola", wamid=wamid)

    assert result.status_code == 200
    [message] = replica.assistant.messages
    assert message.text == "hola"
    assert message.id == wamid
    assert message.lead.phone == DEFAULT_WA_ID

    receipt, reply = graph.message_calls
    assert receipt.kind == "mark_as_read"
    assert receipt.payload["message_id"] == wamid
    assert receipt.payload["typing_indicator"] == {"type": "text"}
    assert reply.kind == "text"
    assert reply.text == "Echo: hola"
    assert reply.recipient == DEFAULT_WA_ID
    for call in (receipt, reply):
        assert call.ok
        assert call.version == "v25.0"
        assert call.phone_number_id == DEFAULT_PHONE_NUMBER_ID
        assert call.authorization == f"Bearer {ACCESS_TOKEN}"


@pytest.mark.asyncio
async def test_interactive_replies_reach_the_assistant(graph, replica):
    async with WebhookDriver(replica.app, APP_SECRET) as driver:
        await driver.send(driver.builder.button_reply("b1", "Send money", reply_to="wamid.MENU"))
        await driver.send(driver.builder.list_reply("2", "Mexico", "MXN"))
    assert [m.text for m in replica.assistant.messages] == ["Send money", "Mexico \u2014 MXN"]
    assert graph.texts() == ["Echo: Send money", "Echo: Mexico \u2014 MXN"]


@pytest.mark.asyncio
async def test_inbound_image_media_is_fetched_from_the_fake(graph, replica, tmp_path):
    fixture = graph.add_media(b"\xff\xd8\xff fake jpeg", "image/jpeg")
    async with WebhookDriver(replica.app, APP_SECRET) as driver:
        result = await driver.send(driver.builder.image(fixture.media_id, caption="my receipt",
                                                        content=fixture.content))
    assert result.status_code == 200

    [message] = replica.assistant.messages
    [attachment] = message.attachments
    assert attachment.type == MessageAttachmentType.IMAGE
    assert attachment.title == "my receipt"
    assert attachment.metadata["file_id"] == fixture.media_id
    assert attachment.metadata["sha256"] == fixture.sha256_b64
    assert attachment.file_url == graph.media_download_url(fixture.media_id)

    [lookup] = graph.calls_for(ROUTE_MEDIA_INFO)
    assert lookup.media_id == fixture.media_id
    assert lookup.authorization == f"Bearer {ACCESS_TOKEN}"

    path = await download_media(attachment.file_url, attachment.mimeType, ACCESS_TOKEN,
                                 file_path=str(tmp_path / "inbound"))
    assert open(path, "rb").read() == fixture.content


@pytest.mark.asyncio
async def test_reactions_and_statuses_do_not_trigger_replies(graph, replica):
    async with WebhookDriver(replica.app, APP_SECRET) as driver:
        reaction = await driver.send(driver.builder.reaction("wamid.OUT"))
        status = await driver.send(driver.builder.status("wamid.OUT", "delivered"))
    assert reaction.status_code == status.status_code == 200
    assert replica.assistant.messages == []
    assert graph.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 500])
async def test_outbound_fault_is_absorbed(graph, replica, status):
    # skip=1 lets the read receipt through and fails the reply.
    graph.inject_fault(ROUTE_MESSAGES, status, skip=1)
    async with WebhookDriver(replica.app, APP_SECRET) as driver:
        first = await driver.send_text("first")
        second = await driver.send_text("second")
    assert first.status_code == second.status_code == 200
    statuses = [(c.kind, c.status_code) for c in graph.message_calls]
    assert statuses == [("mark_as_read", 200), ("text", status),
                        ("mark_as_read", 200), ("text", 200)]
    assert graph.texts() == ["Echo: second"]


@pytest.mark.asyncio
async def test_failed_read_receipt_does_not_block_the_reply(graph, replica):
    graph.inject_fault(ROUTE_MESSAGES, 500)
    async with WebhookDriver(replica.app, APP_SECRET) as driver:
        await driver.send_text("hi")
    assert [(c.kind, c.status_code) for c in graph.message_calls] == [("mark_as_read", 500), ("text", 200)]
    assert graph.texts() == ["Echo: hi"]
