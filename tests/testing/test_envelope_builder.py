import base64
import hashlib
import json

import pytest

from cel.connectors.whatsapp import WhatsappConnector, WhatsappMessage
from cel.testing import (
    DEFAULT_DISPLAY_PHONE_NUMBER,
    DEFAULT_PHONE_NUMBER_ID,
    DEFAULT_WA_ID,
    DEFAULT_WABA_ID,
    MetaEnvelopeBuilder,
    dumps,
    envelope_wamid,
    new_wamid,
)

builder = MetaEnvelopeBuilder(clock=lambda: 1700000000)


def value_of(envelope):
    return envelope["entry"][0]["changes"][0]["value"]


def message_of(envelope):
    return value_of(envelope)["messages"][0]


def test_text_envelope_has_meta_shape():
    envelope = builder.text("hola")

    assert envelope["object"] == "whatsapp_business_account"
    entry = envelope["entry"][0]
    assert entry["id"] == DEFAULT_WABA_ID
    change = entry["changes"][0]
    assert change["field"] == "messages"
    value = change["value"]
    assert value["messaging_product"] == "whatsapp"
    assert value["metadata"] == {"display_phone_number": DEFAULT_DISPLAY_PHONE_NUMBER,
                                 "phone_number_id": DEFAULT_PHONE_NUMBER_ID}
    assert value["contacts"] == [{"profile": {"name": "Test User"}, "wa_id": DEFAULT_WA_ID}]
    msg = value["messages"][0]
    assert msg["from"] == DEFAULT_WA_ID
    assert msg["type"] == "text"
    assert msg["text"] == {"body": "hola"}
    assert msg["timestamp"] == "1700000000"
    assert msg["id"].startswith("wamid.")


def test_wamid_is_unique_by_default_and_fixed_on_demand():
    assert message_of(builder.text("a"))["id"] != message_of(builder.text("a"))["id"]
    wamid = new_wamid()
    first, retry = builder.text("a", wamid=wamid), builder.text("a", wamid=wamid)
    assert envelope_wamid(first) == envelope_wamid(retry) == wamid
    assert dumps(first) == dumps(retry)


def test_sender_and_context_overrides():
    msg = message_of(builder.text("hi", wa_id="5215550001111", timestamp=42))
    assert msg["from"] == "5215550001111"
    assert msg["timestamp"] == "42"


@pytest.mark.parametrize("envelope, type_, content", [
    (builder.button_reply("b1", "Yes"), "interactive",
     {"type": "button_reply", "button_reply": {"id": "b1", "title": "Yes"}}),
    (builder.list_reply("2", "Option", "Detail"), "interactive",
     {"type": "list_reply", "list_reply": {"id": "2", "title": "Option", "description": "Detail"}}),
    (builder.location(19.43, -99.13, name="Zocalo", address="CDMX"), "location",
     {"latitude": 19.43, "longitude": -99.13, "name": "Zocalo", "address": "CDMX"}),
    (builder.reaction("wamid.ORIGINAL", "\u2764\ufe0f"), "reaction",
     {"message_id": "wamid.ORIGINAL", "emoji": "\u2764\ufe0f"}),
])
def test_typed_messages(envelope, type_, content):
    msg = message_of(envelope)
    assert msg["type"] == type_
    assert msg[type_] == content


def test_interactive_reply_context_points_to_the_business_message():
    msg = message_of(builder.button_reply("b1", "Yes", reply_to="wamid.BUTTONS"))
    assert msg["context"] == {"from": DEFAULT_DISPLAY_PHONE_NUMBER, "id": "wamid.BUTTONS"}


def test_media_messages():
    image = message_of(builder.image("111", caption="look", content=b"img"))
    assert image["type"] == "image"
    assert image["image"]["id"] == "111"
    assert image["image"]["caption"] == "look"
    assert image["image"]["mime_type"] == "image/jpeg"
    assert image["image"]["sha256"] == base64.b64encode(hashlib.sha256(b"img").digest()).decode()

    audio = message_of(builder.audio("222"))
    assert audio["type"] == "audio" and audio["audio"]["voice"] is False
    voice = message_of(builder.voice("333"))
    assert voice["type"] == "audio" and voice["audio"]["voice"] is True
    assert voice["audio"]["mime_type"] == "audio/ogg; codecs=opus"

    document = message_of(builder.document("444", "invoice.pdf", caption="Invoice"))
    assert document["type"] == "document"
    assert document["document"]["filename"] == "invoice.pdf"
    assert document["document"]["mime_type"] == "application/pdf"


def test_contacts_message():
    msg = message_of(builder.contacts(formatted_name="Jane Doe", phone="+1 555 000 1111"))
    card = msg["contacts"][0]
    assert card["name"]["formatted_name"] == "Jane Doe"
    assert card["name"]["first_name"] == "Jane"
    assert card["phones"][0]["wa_id"] == "15550001111"


@pytest.mark.parametrize("status", ["sent", "delivered", "read", "failed"])
def test_status_envelopes(status):
    envelope = builder.status("wamid.OUT", status, recipient_id="15559998888")
    value = value_of(envelope)
    assert "messages" not in value
    entry = value["statuses"][0]
    assert entry["id"] == "wamid.OUT"
    assert entry["status"] == status
    assert entry["recipient_id"] == "15559998888"
    assert envelope_wamid(envelope) == "wamid.OUT"
    if status == "failed":
        assert entry["errors"][0]["code"] == 131026
    else:
        assert "errors" not in entry


def test_dumps_is_compact_utf8_json():
    body = dumps(builder.text("año"))
    assert b", " not in body and b": " not in body
    assert "año".encode() in body
    assert json.loads(body)["object"] == "whatsapp_business_account"


def test_envelope_wamid_handles_garbage():
    assert envelope_wamid({}) is None
    assert envelope_wamid({"entry": [{"changes": [{"value": {}}]}]}) is None


# The envelopes must be understood by the real connector models ----------

@pytest.mark.parametrize("envelope, expected", [
    (builder.text("hello"), (True, False)),
    (builder.reaction("wamid.X"), (True, True)),
    (builder.status("wamid.X", "read"), (False, False)),
])
def test_connector_classifies_envelopes(envelope, expected):
    assert WhatsappConnector.changed_field(envelope) == "messages"
    assert (bool(WhatsappConnector.is_message(envelope)), WhatsappConnector.is_reaction(envelope)) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("envelope, text", [
    (builder.text("hello"), "hello"),
    (builder.button_reply("b1", "Yes"), "Yes"),
    (builder.list_reply("1", "Send money", "To Mexico"), "Send money \u2014 To Mexico"),
    (builder.location(1.5, 2.5), "Location: 1.5, 2.5"),
])
async def test_whatsapp_message_parses_builder_output(envelope, text):
    connector = WhatsappConnector(token="t", phone_number_id=DEFAULT_PHONE_NUMBER_ID)
    msg = await WhatsappMessage.load_from_message(envelope, connector=connector, token="t",
                                                  phone_number_id=DEFAULT_PHONE_NUMBER_ID)
    assert msg.text == text
    assert msg.id == envelope_wamid(envelope)
    assert msg.lead.phone == DEFAULT_WA_ID


@pytest.mark.asyncio
async def test_whatsapp_message_parses_contacts():
    envelope = builder.contacts(formatted_name="Jane Doe")
    connector = WhatsappConnector(token="t", phone_number_id=DEFAULT_PHONE_NUMBER_ID)
    msg = await WhatsappMessage.load_from_message(envelope, connector=connector, token="t")
    assert msg.attachments[0].name == "Jane Doe"
