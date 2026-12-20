import pytest
from fastapi.testclient import TestClient
from loguru import logger

from cel.connectors.vapi.vapi_connector import (
    UNAUTHENTICATED_DEPRECATED_WARNING,
    VAPIConnector,
)
from cel.gateway.message_gateway import MessageGateway
from cel.gateway.model.message_gateway_context import MessageGatewayContext


@pytest.fixture
def logs():
    messages = []
    handler_id = logger.add(lambda m: messages.append(m.record), level="WARNING")
    yield messages
    logger.remove(handler_id)


def warning_messages(records) -> list[str]:
    return [r["message"] for r in records if r["level"].name == "WARNING"]


def test_warning_states_both_risks():
    assert "no authentication" in UNAUTHENTICATED_DEPRECATED_WARNING
    assert "POST /vapi/chat/completions" in UNAUTHENTICATED_DEPRECATED_WARNING
    assert "generating costs" in UNAUTHENTICATED_DEPRECATED_WARNING
    assert "impersonate sessions" in UNAUTHENTICATED_DEPRECATED_WARNING
    assert "exfiltrate conversation context" in UNAUTHENTICATED_DEPRECATED_WARNING
    assert "not been updated in over a year" in UNAUTHENTICATED_DEPRECATED_WARNING
    assert "probably does not work" in UNAUTHENTICATED_DEPRECATED_WARNING


def test_instantiation_logs_warning(logs):
    VAPIConnector()
    assert warning_messages(logs) == [UNAUTHENTICATED_DEPRECATED_WARNING]


def test_startup_logs_warning(logs):
    connector = VAPIConnector()
    logs.clear()
    connector.startup(MessageGatewayContext(router=None, webhook_url="https://example.test", app=None))
    assert UNAUTHENTICATED_DEPRECATED_WARNING in warning_messages(logs)


def test_security_warnings():
    assert VAPIConnector().security_warnings() == [
        {"code": "unauthenticated_unmaintained", "message": UNAUTHENTICATED_DEPRECATED_WARNING},
    ]


def test_endpoint_stays_open():
    """Soft mode: the warning must not block requests."""
    gateway = MessageGateway()
    gateway.register_connector(VAPIConnector())
    response = TestClient(gateway.app).post("/vapi/chat/completions",
                                            json={"stream": True, "messages": []})
    assert response.status_code == 200


def test_health_reports_warning():
    connector = VAPIConnector()
    gateway = MessageGateway()
    gateway.register_connector(connector)
    response = TestClient(gateway.app).get("/health/")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "warnings": [{"connector": "vapi", "code": "unauthenticated_unmaintained",
                      "message": UNAUTHENTICATED_DEPRECATED_WARNING}],
    }
