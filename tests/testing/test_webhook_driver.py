import httpx
import pytest

from cel.connectors.whatsapp.whatsapp_connector import verify_signature
from cel.testing import (
    SIGNATURE_HEADER,
    MetaEnvelopeBuilder,
    SignatureMode,
    ThreadedASGIServer,
    WebhookDriver,
    dumps,
    new_wamid,
    sign_body,
)
from tests.testing.support import APP_SECRET, VERIFY_TOKEN, Replica

builder = MetaEnvelopeBuilder()


def test_sign_body_matches_connector_verification():
    body = dumps(builder.text("hi"))
    assert verify_signature(APP_SECRET, body, sign_body(body, APP_SECRET)) is True
    assert verify_signature("other", body, sign_body(body, APP_SECRET)) is False


@pytest.mark.parametrize("mode, valid", [
    (SignatureMode.MISSING, None),
    (SignatureMode.MALFORMED, None),
    (SignatureMode.WRONG_SECRET, False),
    (SignatureMode.TAMPERED, False),
    (SignatureMode.VALID, True),
])
def test_signature_modes(mode, valid):
    driver = WebhookDriver("http://127.0.0.1:1", app_secret=APP_SECRET)
    body = dumps(builder.text("hi"))
    assert verify_signature(APP_SECRET, body, driver.signature_for(body, mode)) is valid


def test_valid_signature_needs_app_secret():
    driver = WebhookDriver("http://127.0.0.1:1")
    with pytest.raises(ValueError):
        driver.signature_for(b"{}", SignatureMode.VALID)
    assert driver.signature_for(b"{}", SignatureMode.MISSING) is None


def test_targets_need_to_be_known_kinds():
    with pytest.raises(ValueError):
        WebhookDriver([])
    with pytest.raises(TypeError):
        WebhookDriver([42])


# Signed deliveries against the real connector ------------------------------

@pytest.mark.asyncio
async def test_valid_signature_is_accepted(graph, replica):
    async with WebhookDriver(replica.app, APP_SECRET) as driver:
        result = await driver.send_text("hi")
    assert result.status_code == 200
    assert result.json == {"success": True}
    assert result.signature == sign_body(result.body, APP_SECRET)
    assert result.response.request.headers[SIGNATURE_HEADER] == result.signature
    assert [m.text for m in replica.assistant.messages] == ["hi"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode, status", [
    (SignatureMode.MISSING, 401),
    (SignatureMode.MALFORMED, 401),
    (SignatureMode.WRONG_SECRET, 403),
    (SignatureMode.TAMPERED, 403),
])
async def test_bad_signatures_are_rejected_before_processing(graph, replica, mode, status):
    async with WebhookDriver(replica.app, APP_SECRET) as driver:
        result = await driver.send_text("hi", signature=mode)
    assert result.status_code == status
    assert result.json == {"detail": "Invalid signature"}
    assert replica.assistant.messages == []
    assert graph.calls == []


@pytest.mark.asyncio
async def test_explicit_signature_header_is_sent_verbatim(replica):
    async with WebhookDriver(replica.app, APP_SECRET) as driver:
        result = await driver.send(builder.text("hi"), signature_header="sha1=deadbeef")
    assert result.status_code == 401
    assert result.signature == "sha1=deadbeef"


# GET verification handshake -------------------------------------------------

@pytest.mark.asyncio
async def test_verify_handshake_echoes_challenge(replica):
    async with WebhookDriver(replica.app, APP_SECRET, verify_token=VERIFY_TOKEN) as driver:
        response = await driver.verify(challenge=1158201444)
    assert response.status_code == 200
    assert response.text == "1158201444"
    assert response.request.url.params["hub.mode"] == "subscribe"


@pytest.mark.asyncio
@pytest.mark.parametrize("token", ["wrong-token", ""])
async def test_verify_handshake_rejects_wrong_token(replica, token):
    async with WebhookDriver(replica.app, APP_SECRET, verify_token=VERIFY_TOKEN) as driver:
        response = await driver.verify(challenge=1, verify_token=token)
    assert response.status_code == 403
    assert response.json() == {"success": False}


@pytest.mark.asyncio
async def test_verify_handshake_without_token_is_rejected(replica):
    async with WebhookDriver(replica.app, APP_SECRET) as driver:
        with pytest.raises(ValueError):
            await driver.verify()
        response = await driver.targets[0].client.get("/whatsapp/", params={"hub.challenge": "1"})
    assert response.status_code == 403


# Duplicate (Meta retry) injection ------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("concurrent", [False, True])
async def test_duplicates_reuse_the_exact_body(graph, replica, concurrent):
    wamid = new_wamid()
    async with WebhookDriver(replica.app, APP_SECRET) as driver:
        results = await driver.send_duplicates(builder.text("retry me", wamid=wamid), copies=3,
                                               concurrent=concurrent)
    assert [r.status_code for r in results] == [200, 200, 200]
    assert {r.wamid for r in results} == {wamid}
    assert len({r.body for r in results}) == 1
    assert len({r.target for r in results}) == 1
    # Without a dedup layer every copy reaches the assistant: this is what
    # an SCL-02 scenario asserts against.
    assert [m.id for m in replica.assistant.messages] == [wamid] * 3
    assert [c.payload["message_id"] for c in graph.read_receipts] == [wamid] * 3


@pytest.mark.asyncio
async def test_duplicates_can_spread_over_replicas(graph):
    a, b = Replica(graph, "a"), Replica(graph, "b")
    wamid = new_wamid()
    async with WebhookDriver({"a": a.app, "b": b.app}, APP_SECRET) as driver:
        spread = await driver.send_duplicates(builder.text("x", wamid=wamid), copies=4, spread=True)
        pinned = await driver.send_duplicates(builder.text("y"), copies=3, targets=["b", 0])
    assert [r.target for r in spread] == ["a", "b", "a", "b"]
    assert [r.target for r in pinned] == ["b", "a", "b"]
    assert [m.id for m in a.assistant.messages][:2] == [wamid, wamid]
    assert len(a.assistant.messages) == 3 and len(b.assistant.messages) == 4


@pytest.mark.asyncio
async def test_duplicates_need_at_least_one_copy(replica):
    async with WebhookDriver(replica.app, APP_SECRET) as driver:
        with pytest.raises(ValueError):
            await driver.send_duplicates(builder.text("x"), copies=0)


# Multi-replica targets -------------------------------------------------------

@pytest.mark.asyncio
async def test_round_robin_over_in_process_replicas(graph):
    replicas = [Replica(graph, "a"), Replica(graph, "b"), Replica(graph, "c")]
    async with WebhookDriver([r.app for r in replicas], APP_SECRET) as driver:
        assert driver.target_names == ["replica-0", "replica-1", "replica-2"]
        results = [await driver.send_text(f"m{i}") for i in range(6)]
    assert [r.target for r in results] == ["replica-0", "replica-1", "replica-2"] * 2
    assert [[m.text for m in r.assistant.messages] for r in replicas] == [["m0", "m3"], ["m1", "m4"],
                                                                          ["m2", "m5"]]
    assert sorted(graph.texts()) == sorted(f"Echo: m{i}" for i in range(6))


@pytest.mark.asyncio
async def test_explicit_target_selection(graph):
    a, b = Replica(graph, "a"), Replica(graph, "b")
    async with WebhookDriver({"pod-a": a.app, "pod-b": b.app}, APP_SECRET) as driver:
        await driver.send_text("to b", target="pod-b")
        await driver.send_text("to a", target=0)
        results = await driver.broadcast(builder.text("everyone"))
        with pytest.raises(KeyError):
            driver.pick_target("pod-z")
    assert [r.target for r in results] == ["pod-a", "pod-b"]
    assert [m.text for m in a.assistant.messages] == ["to a", "everyone"]
    assert [m.text for m in b.assistant.messages] == ["to b", "everyone"]


@pytest.mark.asyncio
async def test_round_robin_over_live_http_replicas(graph):
    """Same scenario over real sockets, like pods behind a load balancer."""
    a, b = Replica(graph, "a"), Replica(graph, "b")
    async with ThreadedASGIServer(a.app) as server_a, ThreadedASGIServer(b.app) as server_b:
        async with WebhookDriver([server_a.url, server_b.url], APP_SECRET,
                                 verify_token=VERIFY_TOKEN) as driver:
            results = [await driver.send_text(f"live {i}") for i in range(4)]
            handshake = await driver.verify(challenge=7, target=1)
            rejected = await driver.send_text("unsigned", signature=SignatureMode.MISSING)
        # A live server answers before its background task finishes.
        await graph.async_wait_for(lambda calls: len([c for c in calls if c.text]) == 4)
    assert [r.status_code for r in results] == [200] * 4
    assert [r.target for r in results] == ["replica-0", "replica-1"] * 2
    assert handshake.status_code == 200 and handshake.text == "7"
    assert rejected.status_code == 401
    assert [m.text for m in a.assistant.messages] == ["live 0", "live 2"]
    assert [m.text for m in b.assistant.messages] == ["live 1", "live 3"]
    assert sorted(graph.texts()) == [f"Echo: live {i}" for i in range(4)]


@pytest.mark.asyncio
async def test_existing_httpx_client_is_not_closed_by_driver(replica):
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=replica.app), base_url="http://testserver")
    async with WebhookDriver(client, APP_SECRET) as driver:
        assert (await driver.send_text("hi")).status_code == 200
    assert not client.is_closed
    await client.aclose()
