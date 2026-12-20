import hashlib
import hmac
import json
import ssl

import certifi
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from loguru import logger

from cel.connectors.whatsapp import WhatsappLead
from cel.connectors.whatsapp import whatsapp_connector as module
from cel.connectors.whatsapp.whatsapp_connector import (
    UNSIGNED_WEBHOOK_WARNING,
    UNVERIFIED_TLS_WARNING,
    WhatsappConnector,
)
from cel.gateway.message_gateway import MessageGateway
from cel.gateway.model.message_gateway_context import MessageGatewayContext

APP_SECRET = "0123456789abcdef0123456789abcdef"
BODY = json.dumps({
    "object": "whatsapp_business_account",
    "entry": [{"changes": [{"field": "messages",
                            "value": {"metadata": {"display_phone_number": "15550001111"}}}]}],
}).encode()


def sign(body: bytes, secret: str = APP_SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def make_connector(**kwargs) -> WhatsappConnector:
    return WhatsappConnector(token="token", phone_number_id="123", **kwargs)


@pytest.fixture
def logs():
    messages = []
    handler_id = logger.add(lambda m: messages.append(m.record), level="WARNING")
    yield messages
    logger.remove(handler_id)


def warning_messages(records) -> list[str]:
    return [r["message"] for r in records if r["level"].name == "WARNING"]


def webhook_client(connector):
    processed = []

    async def record(data):
        processed.append(data)

    connector._WhatsappConnector__process_message = record
    app = FastAPI()
    app.include_router(connector.get_router())
    return TestClient(app), processed


def run_startup(connector):
    connector.startup(MessageGatewayContext(router=None, webhook_url="https://example.test", app=None))


# SEC-01: webhook signature ------------------------------------------------

def test_valid_signature_is_accepted_and_processed():
    client, processed = webhook_client(make_connector(app_secret=APP_SECRET))
    response = client.post("/whatsapp/", content=BODY, headers={"X-Hub-Signature-256": sign(BODY)})
    assert response.status_code == 200
    assert response.json() == {"success": True}
    assert processed == [json.loads(BODY)]


def test_uppercase_hex_signature_is_accepted():
    client, processed = webhook_client(make_connector(app_secret=APP_SECRET))
    header = "sha256=" + sign(BODY)[len("sha256="):].upper()
    response = client.post("/whatsapp/", content=BODY, headers={"X-Hub-Signature-256": header})
    assert response.status_code == 200
    assert len(processed) == 1


def test_signature_is_checked_against_raw_bytes():
    """Re-serializing the JSON would change the bytes Meta signed."""
    raw = b'{"object":  "whatsapp_business_account", "entry": []}'
    client, processed = webhook_client(make_connector(app_secret=APP_SECRET))
    response = client.post("/whatsapp/", content=raw, headers={"X-Hub-Signature-256": sign(raw)})
    assert response.status_code == 200
    assert len(processed) == 1


@pytest.mark.parametrize("header", [
    sign(BODY, secret="another-secret"),
    sign(BODY + b" "),
])
def test_invalid_signature_is_rejected(header):
    client, processed = webhook_client(make_connector(app_secret=APP_SECRET))
    response = client.post("/whatsapp/", content=BODY, headers={"X-Hub-Signature-256": header})
    assert response.status_code == 403
    assert processed == []


def test_missing_signature_is_rejected():
    client, processed = webhook_client(make_connector(app_secret=APP_SECRET))
    response = client.post("/whatsapp/", content=BODY)
    assert response.status_code == 401
    assert processed == []


@pytest.mark.parametrize("header", [
    "",
    hmac.new(APP_SECRET.encode(), BODY, hashlib.sha256).hexdigest(),
    "sha1=" + hmac.new(APP_SECRET.encode(), BODY, hashlib.sha1).hexdigest(),
    "sha256=",
    "sha256=not-hex",
    "sha256=" + "a" * 63,
    ("sha256=" + "é" * 64).encode("latin-1"),
])
def test_malformed_signature_is_rejected(header):
    client, processed = webhook_client(make_connector(app_secret=APP_SECRET))
    response = client.post("/whatsapp/", content=BODY, headers={"X-Hub-Signature-256": header})
    assert response.status_code == 401
    assert processed == []


def test_rejection_is_not_swallowed_for_invalid_json():
    client, processed = webhook_client(make_connector(app_secret=APP_SECRET))
    response = client.post("/whatsapp/", content=b"not json", headers={"X-Hub-Signature-256": "sha256=bad"})
    assert response.status_code == 401
    assert processed == []


@pytest.mark.parametrize("secret", [None, "", "   "])
def test_soft_mode_accepts_unsigned_webhooks(secret):
    connector = make_connector(app_secret=secret)
    assert connector.app_secret is None
    client, processed = webhook_client(connector)
    response = client.post("/whatsapp/", content=BODY)
    assert response.status_code == 200
    assert processed == [json.loads(BODY)]


def test_soft_mode_warns_on_startup(logs):
    run_startup(make_connector(ssl=True))
    assert UNSIGNED_WEBHOOK_WARNING in warning_messages(logs)
    assert "hard failure in a future version" in UNSIGNED_WEBHOOK_WARNING


def test_signed_mode_does_not_warn_on_startup(logs):
    run_startup(make_connector(app_secret=APP_SECRET, ssl=True))
    assert UNSIGNED_WEBHOOK_WARNING not in warning_messages(logs)


# SEC-02: TLS verification -------------------------------------------------

def test_default_keeps_tls_verification_disabled():
    assert make_connector().ssl is False


def test_ssl_true_is_passed_through():
    connector = make_connector(ssl=True)
    assert connector.ssl is True
    assert all(w["code"] != "tls_unverified" for w in connector.security_warnings())


def test_ssl_context_is_used():
    context = ssl.create_default_context()
    connector = make_connector(ssl_context=context)
    assert connector.ssl is context
    assert all(w["code"] != "tls_unverified" for w in connector.security_warnings())


def test_ca_bundle_path_builds_a_verifying_context():
    connector = make_connector(ca_bundle_path=certifi.where())
    assert isinstance(connector.ssl, ssl.SSLContext)
    assert connector.ssl.verify_mode == ssl.CERT_REQUIRED
    assert connector.ssl.check_hostname is True
    assert all(w["code"] != "tls_unverified" for w in connector.security_warnings())


def test_ca_bundle_path_must_exist():
    with pytest.raises(FileNotFoundError):
        make_connector(ca_bundle_path="/does/not/exist.pem")


def test_ssl_context_and_ca_bundle_path_are_exclusive():
    with pytest.raises(ValueError):
        make_connector(ssl_context=ssl.create_default_context(), ca_bundle_path=certifi.where())


def test_ssl_context_must_be_an_ssl_context():
    with pytest.raises(TypeError):
        make_connector(ssl_context="not-a-context")


def test_unverified_tls_warns_on_startup(logs):
    run_startup(make_connector(app_secret=APP_SECRET))
    assert UNVERIFIED_TLS_WARNING in warning_messages(logs)
    assert "hard failure in a future version" in UNVERIFIED_TLS_WARNING


def test_verified_tls_does_not_warn_on_startup(logs):
    run_startup(make_connector(app_secret=APP_SECRET, ssl_context=ssl.create_default_context()))
    assert UNVERIFIED_TLS_WARNING not in warning_messages(logs)


class FakeResponse:
    status = 200

    async def json(self):
        return {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class FakeSession:
    def __init__(self, connector=None, **kwargs):
        self.connector = connector

    def post(self, *args, **kwargs):
        return FakeResponse()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


@pytest.fixture
def tcp_connector_ssl(monkeypatch):
    seen = []

    def fake_tcp_connector(*args, ssl=None, **kwargs):
        seen.append(ssl)
        return object()

    monkeypatch.setattr(module.aiohttp, "TCPConnector", fake_tcp_connector)
    monkeypatch.setattr(module.aiohttp, "ClientSession", FakeSession)
    return seen


OUTBOUND_CALLS = {
    "mark_as_read": lambda c, lead: c._WhatsappConnector__mark_as_read("wamid.1"),
    "send_text_message": lambda c, lead: c.send_text_message(lead, "hi"),
    "send_reaction": lambda c, lead: c.send_reaction(lead, "wamid.1", "👍"),
    "send_button": lambda c, lead: c._send_button({"action": {}}, {"to": "15550002222"}),
    "send_select": lambda c, lead: c._send_select({"type": "list"}, {"to": "15550002222"}),
    "send_reply_button": lambda c, lead: c._send_reply_button({"action": {"buttons": []}},
                                                              {"to": "15550002222"}),
    "send_cta_url": lambda c, lead: c._send_cta_url({"type": "cta_url"}, {"to": "15550002222"}),
}


SSL_OPTIONS = {
    "default": lambda: {},
    "ssl_true": lambda: {"ssl": True},
    "ssl_context": lambda: {"ssl_context": ssl.create_default_context()},
    "ca_bundle_path": lambda: {"ca_bundle_path": certifi.where()},
}


@pytest.mark.asyncio
@pytest.mark.parametrize("call", OUTBOUND_CALLS.values(), ids=OUTBOUND_CALLS.keys())
@pytest.mark.parametrize("options", SSL_OPTIONS.values(), ids=SSL_OPTIONS.keys())
async def test_outbound_calls_use_resolved_ssl(tcp_connector_ssl, call, options):
    kwargs = options()
    connector = make_connector(**kwargs)
    lead = WhatsappLead(phone="15550002222", connector=connector)

    await call(connector, lead)

    assert len(tcp_connector_ssl) == 1
    passed = tcp_connector_ssl[0]
    assert passed is connector.ssl
    if "ssl_context" in kwargs:
        assert passed is kwargs["ssl_context"]
    elif "ca_bundle_path" in kwargs:
        assert isinstance(passed, ssl.SSLContext)
    else:
        assert passed is kwargs.get("ssl", False)


# Health check -------------------------------------------------------------

def health(connector) -> dict:
    gateway = MessageGateway()
    gateway.register_connector(connector)
    response = TestClient(gateway.app).get("/health/")
    assert response.status_code == 200
    return response.json()


def test_health_reports_soft_mode_warnings():
    connector = make_connector()
    body = health(connector)
    assert body["status"] == "ok"
    assert body["warnings"] == [
        {"connector": connector.name(), "code": "webhook_signature_unverified",
         "message": UNSIGNED_WEBHOOK_WARNING},
        {"connector": connector.name(), "code": "tls_unverified",
         "message": UNVERIFIED_TLS_WARNING},
    ]


def test_health_reports_only_the_active_warning():
    body = health(make_connector(app_secret=APP_SECRET))
    assert [w["code"] for w in body["warnings"]] == ["tls_unverified"]


def test_health_is_unchanged_when_fully_verified():
    body = health(make_connector(app_secret=APP_SECRET, ssl_context=ssl.create_default_context()))
    assert body == {"status": "ok"}


def test_health_ignores_connectors_without_security_warnings():
    class LegacyConnector:
        def pause(self):
            pass

    gateway = MessageGateway()
    gateway.connectors.append(LegacyConnector())
    response = TestClient(gateway.app).get("/health/")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
