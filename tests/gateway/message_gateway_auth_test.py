import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient

from cel.gateway.message_gateway import MessageGateway

API_KEY = "s3cr3t"


class SpyConnector:
    """Minimal stand-in for a connector: only records pause/resume."""

    def __init__(self):
        self.paused = False
        self.pause_calls = 0
        self.resume_calls = 0

    def pause(self):
        self.paused = True
        self.pause_calls += 1

    def resume(self):
        self.paused = False
        self.resume_calls += 1


class RoutedMiddleware:
    """Middleware exposing an HTTP route through setup()."""

    def __init__(self):
        self.hits = 0

    def setup(self, router: APIRouter):
        @router.get("/ping")
        async def ping():
            self.hits += 1
            return {"pong": True}

    async def __call__(self, message, connector, assistant):
        return True


@pytest.fixture
def connector():
    return SpyConnector()


@pytest.fixture
def middleware():
    return RoutedMiddleware()


def build_client(connector, middleware, api_key):
    gateway = MessageGateway(gateway_api_key=api_key)
    gateway.connectors.append(connector)
    gateway.register_middleware(middleware)
    return gateway, TestClient(gateway.app)


@pytest.fixture
def client(connector, middleware):
    _, client = build_client(connector, middleware, API_KEY)
    return client


# --- gateway_api_key configured -------------------------------------------

def test_pause_and_resume_run_with_a_valid_key(client, connector):
    response = client.post("/gateway/pause", headers={"x-api-key": API_KEY})
    assert response.status_code == 200
    assert response.json() == {"message": "paused"}
    assert connector.paused is True

    response = client.post("/gateway/resume", headers={"x-api-key": API_KEY})
    assert response.status_code == 200
    assert response.json() == {"message": "resumed"}
    assert connector.paused is False


@pytest.mark.parametrize("path", ["/gateway/pause", "/gateway/resume"])
def test_get_on_admin_routes_is_not_allowed(client, connector, path):
    response = client.get(path, headers={"x-api-key": API_KEY})
    assert response.status_code == 405
    assert connector.pause_calls == 0
    assert connector.resume_calls == 0


@pytest.mark.parametrize("path", ["/gateway/pause", "/gateway/resume"])
def test_missing_key_is_rejected_without_running_the_route(client, connector, path):
    """Regression: the middleware used to call the route first and only then
    stamp a 401 on the response, so the gateway was already paused."""
    response = client.post(path)
    assert response.status_code == 401
    assert connector.pause_calls == 0
    assert connector.resume_calls == 0


@pytest.mark.parametrize("bad_key", ["wrong", "", API_KEY + "x", API_KEY[:-1], "s3cr3T"])
def test_invalid_key_is_rejected_without_running_the_route(client, connector, bad_key):
    response = client.post("/gateway/pause", headers={"x-api-key": bad_key})
    assert response.status_code == 401
    assert connector.pause_calls == 0
    assert connector.paused is False


def test_non_ascii_key_is_rejected_cleanly(client, connector):
    response = client.post("/gateway/pause", headers={"x-api-key": "clave-ñ".encode("utf-8")})
    assert response.status_code == 401
    assert connector.pause_calls == 0


def test_custom_header_name_is_honored(connector):
    gateway = MessageGateway(gateway_api_key=API_KEY, gateway_api_key_header="x-admin-token")
    gateway.connectors.append(connector)
    client = TestClient(gateway.app)

    assert client.post("/gateway/pause", headers={"x-api-key": API_KEY}).status_code == 401
    assert client.post("/gateway/pause", headers={"x-admin-token": API_KEY}).status_code == 200
    assert connector.paused is True


def test_middleware_routes_are_secured(client, middleware):
    assert client.get("/middlewares/RoutedMiddleware/ping").status_code == 401
    assert client.get("/middlewares/RoutedMiddleware/ping",
                      headers={"x-api-key": "wrong"}).status_code == 401
    assert middleware.hits == 0

    response = client.get("/middlewares/RoutedMiddleware/ping", headers={"x-api-key": API_KEY})
    assert response.status_code == 200
    assert middleware.hits == 1


def test_unsecured_route_needs_no_key(client):
    assert client.get("/health/").status_code == 200


# --- constant-time key check ----------------------------------------------

def test_is_valid_api_key(connector, middleware):
    gateway, _ = build_client(connector, middleware, API_KEY)
    assert gateway.is_valid_api_key(API_KEY) is True
    assert gateway.is_valid_api_key("wrong") is False
    assert gateway.is_valid_api_key("") is False
    assert gateway.is_valid_api_key(None) is False
    assert gateway.is_valid_api_key("clave-ñ") is False


def test_is_valid_api_key_uses_compare_digest(monkeypatch, connector, middleware):
    import cel.gateway.message_gateway as mg

    calls = []
    real = mg.hmac.compare_digest

    def spy(a, b):
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(mg.hmac, "compare_digest", spy)
    gateway, _ = build_client(connector, middleware, API_KEY)
    assert gateway.is_valid_api_key(API_KEY) is True
    assert calls == [(API_KEY.encode(), API_KEY.encode())]


# --- gateway_api_key not configured ---------------------------------------

@pytest.mark.parametrize("api_key", [None, ""])
@pytest.mark.parametrize("method", ["get", "post"])
@pytest.mark.parametrize("path", ["/gateway/pause", "/gateway/resume"])
def test_admin_routes_are_not_exposed_without_api_key(connector, middleware, api_key, method, path):
    _, client = build_client(connector, middleware, api_key)
    response = getattr(client, method)(path)
    assert response.status_code == 404
    assert connector.pause_calls == 0
    assert connector.resume_calls == 0


@pytest.mark.parametrize("api_key", [None, ""])
def test_middleware_routes_are_not_exposed_without_api_key(connector, middleware, api_key):
    gateway, client = build_client(connector, middleware, api_key)
    assert client.get("/middlewares/RoutedMiddleware/ping").status_code == 404
    assert middleware.hits == 0
    # The middleware still takes part in message processing.
    assert middleware in gateway.middlewares


@pytest.mark.parametrize("api_key", [None, ""])
def test_health_is_available_without_api_key(connector, middleware, api_key):
    _, client = build_client(connector, middleware, api_key)
    assert client.get("/health/").status_code == 200
