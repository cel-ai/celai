import asyncio
import time

import httpx
import pytest

from cel.connectors.whatsapp import WhatsappLead
from cel.connectors.whatsapp.model.media_utils import (
    delete_media,
    download_media,
    query_media_url,
    upload_media,
)
from cel.testing import (
    ANY_ROUTE,
    ROUTE_MEDIA_DOWNLOAD,
    ROUTE_MEDIA_INFO,
    ROUTE_MEDIA_UPLOAD,
    ROUTE_MESSAGES,
    FakeGraphAPI,
    WebhookDriver,
    graph_error,
)
from tests.testing.support import ACCESS_TOKEN, APP_SECRET

AUTH = {"Authorization": f"Bearer {ACCESS_TOKEN}"}
TEXT = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": "15551234567",
        "type": "text", "text": {"preview_url": False, "body": "hi"}}


def post(graph, payload, path="/v25.0/123/messages", headers=AUTH):
    return httpx.post(graph.url + path, json=payload, headers=headers)


def test_base_url_includes_version(graph):
    assert graph.base_url == f"{graph.url}/v25.0"
    assert graph.url.startswith("http://127.0.0.1:")


def test_text_message_is_captured_with_realistic_response(graph):
    response = post(graph, TEXT)
    assert response.status_code == 200
    body = response.json()
    assert body["messaging_product"] == "whatsapp"
    assert body["contacts"] == [{"input": "15551234567", "wa_id": "15551234567"}]
    assert body["messages"][0]["id"].startswith("wamid.FAKE")

    [call] = graph.sent_messages
    assert call.kind == "text"
    assert call.text == "hi"
    assert call.version == "v25.0"
    assert call.phone_number_id == "123"
    assert call.authorization == AUTH["Authorization"]
    assert call.recipient == "15551234567"
    assert call.wamid == body["messages"][0]["id"]


def test_unversioned_messages_path(graph):
    assert post(graph, TEXT, path="/123/messages").status_code == 200
    assert graph.sent_messages[0].version is None


def test_mark_as_read_is_a_read_receipt(graph):
    receipt = {"messaging_product": "whatsapp", "status": "read", "message_id": "wamid.IN"}
    response = post(graph, receipt)
    assert response.json() == {"success": True}
    assert graph.sent_messages == []
    assert graph.read_receipts[0].kind == "mark_as_read"


@pytest.mark.parametrize("payload, reason", [
    ({**TEXT, "messaging_product": "sms"}, "messaging_product"),
    ({k: v for k, v in TEXT.items() if k != "to"}, "'to' or 'recipient'"),
    ({**TEXT, "text": {"body": ""}}, "text.body"),
    ({**TEXT, "type": "carrier_pigeon"}, "Unsupported message type"),
    ({**TEXT, "type": "image", "image": {}}, "image.id or image.link"),
    ({**TEXT, "type": "reaction", "reaction": {"emoji": "x"}}, "reaction.message_id"),
    ({**TEXT, "type": "interactive", "interactive": {"type": "button", "action": {"buttons": []}}},
     "1 to 3 buttons"),
    ({**TEXT, "type": "interactive", "interactive": {"type": "list", "action": {"sections": []}}},
     "sections with rows"),
    ({**TEXT, "type": "interactive", "interactive": {"type": "cta_url", "action": {"parameters": {}}}},
     "cta_url"),
    ({"messaging_product": "whatsapp", "status": "read"}, "message_id"),
    (["not", "an", "object"], "JSON object"),
])
def test_invalid_payloads_are_rejected(graph, payload, reason):
    response = post(graph, payload)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == 100
    [call] = graph.message_calls
    assert reason in call.error
    assert graph.sent_messages == []


def test_non_strict_mode_accepts_anything():
    with FakeGraphAPI(strict=False) as graph:
        assert post(graph, {"hello": "world"}).status_code == 200


def test_missing_bearer_token_is_401(graph):
    response = post(graph, TEXT, headers={})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == 190
    with FakeGraphAPI(require_auth=False) as open_graph:
        assert post(open_graph, TEXT, headers={}).status_code == 200


# Media ----------------------------------------------------------------------

@pytest.mark.asyncio
async def test_media_lookup_and_download_are_served_offline(graph, tmp_path):
    fixture = graph.add_media(b"\x89PNG fixture", "image/png", media_id="987654321")

    url = await query_media_url(fixture.media_id, ACCESS_TOKEN, base_url=graph.base_url)
    assert url == graph.media_download_url("987654321")

    info = httpx.get(f"{graph.base_url}/987654321", headers=AUTH).json()
    assert info == {"messaging_product": "whatsapp", "url": url, "mime_type": "image/png",
                    "sha256": fixture.sha256_hex, "file_size": len(b"\x89PNG fixture"),
                    "id": "987654321"}

    path = await download_media(url, "image/png", ACCESS_TOKEN, file_path=str(tmp_path / "media"))
    assert path.endswith("media.png")
    assert open(path, "rb").read() == b"\x89PNG fixture"
    assert [c.route for c in graph.calls] == [ROUTE_MEDIA_INFO, ROUTE_MEDIA_INFO, ROUTE_MEDIA_DOWNLOAD]


@pytest.mark.asyncio
async def test_unknown_media_is_404(graph):
    from cel.connectors.whatsapp.errors import WhatsAppMediaError

    with pytest.raises(WhatsAppMediaError) as exc_info:
        await query_media_url("missing", ACCESS_TOKEN, base_url=graph.base_url)
    assert exc_info.value.status_code == 404
    assert exc_info.value.media_id == "missing"

    response = httpx.get(graph.media_download_url("missing"), headers=AUTH)
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_media_upload_and_delete(graph, tmp_path):
    source = tmp_path / "receipt.pdf"
    source.write_bytes(b"%PDF-1.4 test")

    uploaded = await upload_media(str(source), ACCESS_TOKEN, "123", base_url=graph.base_url)
    media_id = uploaded["id"]
    fixture = graph.media[media_id]
    assert fixture.content == b"%PDF-1.4 test"
    assert fixture.mime_type == "application/pdf"
    assert fixture.filename.endswith("receipt.pdf")
    [call] = graph.calls_for(ROUTE_MEDIA_UPLOAD)
    assert call.payload["messaging_product"]["content"] == b"whatsapp"

    assert await delete_media(media_id, ACCESS_TOKEN, base_url=graph.base_url) == {"success": True}
    assert media_id not in graph.media


def test_upload_without_file_is_400(graph):
    response = httpx.post(f"{graph.base_url}/123/media", headers=AUTH,
                          files={"messaging_product": (None, "whatsapp")})
    assert response.status_code == 400


# Fault injection --------------------------------------------------------------

@pytest.mark.parametrize("status, code", [(429, 130429), (500, 131000), (400, 100), (401, 190)])
def test_injected_status_uses_meta_error_body(graph, status, code):
    graph.inject_fault(ROUTE_MESSAGES, status)
    response = post(graph, TEXT)
    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    assert graph.message_calls[0].fault is not None
    assert post(graph, TEXT).status_code == 200


def test_fault_skip_times_and_custom_body(graph):
    fault = graph.inject_fault(ROUTE_MESSAGES, 503, skip=1, times=2, body={"error": {"code": 1}})
    statuses = [post(graph, TEXT).status_code for _ in range(5)]
    assert statuses == [200, 503, 503, 200, 200]
    assert fault.fired == 2 and fault.exhausted
    assert graph.message_calls[1].response == {"error": {"code": 1}}


def test_persistent_fault_on_any_route_until_cleared(graph):
    graph.add_media(b"x", "image/jpeg", media_id="1")
    graph.inject_fault(ANY_ROUTE, 500, times=None)
    assert post(graph, TEXT).status_code == 500
    assert httpx.get(f"{graph.base_url}/1", headers=AUTH).status_code == 500
    graph.clear_faults()
    assert post(graph, TEXT).status_code == 200


def test_fault_only_hits_its_route(graph):
    graph.add_media(b"x", "image/jpeg", media_id="1")
    graph.inject_fault(ROUTE_MEDIA_INFO, 429)
    assert post(graph, TEXT).status_code == 200
    assert httpx.get(f"{graph.base_url}/1", headers=AUTH).status_code == 429


def test_injected_latency(graph):
    graph.inject_latency(0.3, ROUTE_MESSAGES, times=1)
    started = time.monotonic()
    assert post(graph, TEXT).status_code == 200
    assert time.monotonic() - started >= 0.3
    started = time.monotonic()
    post(graph, TEXT)
    assert time.monotonic() - started < 0.3
    assert [c.fault is not None for c in graph.message_calls] == [True, False]


def test_reset_forgets_calls_and_faults(graph):
    graph.inject_fault(ROUTE_MESSAGES, 500, times=None)
    post(graph, TEXT)
    graph.reset()
    assert graph.calls == []
    assert post(graph, TEXT).status_code == 200


def test_wait_for_times_out(graph):
    with pytest.raises(TimeoutError):
        graph.wait_for(1, timeout=0.05)


def test_graph_error_shape():
    body = graph_error(429)
    assert body["error"]["code"] == 130429
    assert body["error"]["type"] == "OAuthException"
    assert body["error"]["message"].startswith("(#130429)")


# Connector outbound payloads ---------------------------------------------------

@pytest.mark.asyncio
async def test_every_connector_send_path_reaches_the_fake(graph, replica):
    connector = replica.connector
    lead = WhatsappLead(phone="15551234567", connector=connector)

    await connector.send_text_message(lead, "plain", reply_to="wamid.Q")
    await connector.send_buttons_message(lead, "Pick one", ["Yes", "No"], header="Hdr", footer="Ftr")
    await connector.send_select_message(lead, "Choose", ["A", {"title": "B", "description": "bee"}],
                                        button_text="Options", list_title="Letters")
    await connector.send_link_message(lead, "Open", [{"text": "Docs", "url": "https://example.com"}])
    await connector.send_reaction(lead, "wamid.IN", "\U0001F44D")
    await connector.send_document_message(lead, b"%PDF-1.4 doc", "statement.pdf", caption="Statement")

    assert [c.error for c in graph.message_calls] == [None] * 6
    kinds = [(c.kind, c.interactive_type) for c in graph.sent_messages]
    assert kinds == [("text", None), ("interactive", "button"), ("interactive", "list"),
                     ("interactive", "cta_url"), ("reaction", None), ("document", None)]
    sent = graph.sent_messages
    assert sent[0].payload["context"] == {"message_id": "wamid.Q"}
    assert sent[1].payload["interactive"]["header"] == {"type": "text", "text": "Hdr"}
    assert sent[2].payload["interactive"]["action"]["sections"][0]["rows"][1]["description"] == "bee"
    assert sent[3].payload["interactive"]["action"]["parameters"]["url"] == "https://example.com"
    assert sent[4].payload["reaction"] == {"message_id": "wamid.IN", "emoji": "\U0001F44D"}
    assert all(c.authorization == f"Bearer {ACCESS_TOKEN}" for c in graph.calls)

    # Documents go through pywa: upload first, then send by media id.
    [upload] = graph.calls_for(ROUTE_MEDIA_UPLOAD)
    document = sent[5].payload["document"]
    assert graph.media[document["id"]].content == b"%PDF-1.4 doc"
    assert document["filename"] == "statement.pdf"
    assert upload.phone_number_id == connector.phone_number_id


# Status webhooks back to the app -------------------------------------------------

@pytest.mark.asyncio
async def test_emit_statuses_for_sent_messages(graph, replica):
    post(graph, TEXT)
    async with WebhookDriver(replica.app, APP_SECRET) as driver:
        results = await graph.emit_statuses(driver)
        failed = await graph.emit_status(driver, "wamid.OTHER", "failed")
    assert [r.status_code for r in results] == [200, 200, 200]
    statuses = [r.response.request.content for r in results]
    for body, status in zip(statuses, ["sent", "delivered", "read"]):
        assert f'"status":"{status}"'.encode() in body
        assert graph.sent_messages[0].wamid.encode() in body
    assert failed.status_code == 200 and b'"code":131026' in failed.body
    # Status webhooks never reach the assistant or trigger outbound calls.
    await asyncio.sleep(0)
    assert replica.assistant.messages == []
    assert len(graph.calls) == 1
