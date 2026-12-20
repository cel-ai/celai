"""SCL-03: HttpCallbackProvider backed by Redis, shared by several pods."""
import asyncio
import json

import fakeredis
import httpx
import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from redis.exceptions import ResponseError

from cel.gateway.http_callbacks import DEFAULT_CALLBACK_KEY_PREFIX, HttpCallbackProvider
from cel.gateway.model.conversation_lead import ConversationLead
from cel.gateway.model.message_gateway_context import MessageGatewayContext

SECRET_KEY = "test-secret-key"
ENCRYPTION_KEY = b"test-encryption-key-32-bytes!!!!"


def token_of(url: str) -> str:
    return url.rsplit("/", 1)[1]


class Pod:
    """One replica: its own provider, FastAPI app and Redis client, on a shared Redis server."""

    def __init__(self, redis, handlers=None, http_verb="GET", **kwargs):
        self.provider = HttpCallbackProvider(endpoint="callback",
                                             http_verb=http_verb,
                                             secret_key=SECRET_KEY,
                                             encryption_key=ENCRYPTION_KEY,
                                             redis=redis,
                                             named_handlers=handlers,
                                             **kwargs)
        self.app = FastAPI()
        self.provider.setup(MessageGatewayContext(router=APIRouter(),
                                                  webhook_url="http://testserver",
                                                  app=self.app))

    def http(self):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                 base_url="http://testserver", follow_redirects=False)


@pytest.fixture
def server():
    return fakeredis.FakeServer()


@pytest.fixture
def calls():
    return []


@pytest.fixture
def handlers(calls):
    async def payment_done(lead, params):
        calls.append(("payment_done", lead.get_session_id(), params))
        return {"paid": True}

    def signature_done(lead, params):
        calls.append(("signature_done", lead.get_session_id(), params))

    return {"payment_done": payment_done, "signature_done": signature_done}


def async_redis(server):
    return fakeredis.aioredis.FakeRedis(server=server)


# --- cross-pod behaviour (async client) ---------------------------------------------

@pytest.mark.asyncio
async def test_link_created_on_one_pod_is_served_by_another(server, handlers, calls):
    pod_a = Pod(async_redis(server), handlers)
    pod_b = Pod(async_redis(server), handlers)
    lead = ConversationLead()

    url = await pod_a.provider.acreate_callback(lead, "payment_done")

    async with pod_b.http() as http:
        response = await http.get(url, params={"status": "paid"})
    assert response.status_code == 200
    assert response.json() == {"paid": True}
    assert calls == [("payment_done", lead.get_session_id(), {"status": "paid"})]

    # Single use: the other pod cannot replay it.
    async with pod_a.http() as http:
        assert (await http.get(url)).status_code == 401
    assert len(calls) == 1
    assert pod_a.provider.handlers == {} and pod_b.provider.handlers == {}


@pytest.mark.asyncio
async def test_concurrent_calls_on_two_pods_run_a_single_use_handler_once(server, calls):
    async def slow(lead, params):
        calls.append("run")
        await asyncio.sleep(0.05)
        return {"ok": True}

    pod_a = Pod(async_redis(server), {"slow": slow})
    pod_b = Pod(async_redis(server), {"slow": slow})
    url = await pod_a.provider.acreate_callback(ConversationLead(), slow)

    async with pod_a.http() as http_a, pod_b.http() as http_b:
        responses = await asyncio.gather(*(http.get(url) for http in (http_a, http_b, http_a, http_b)))

    assert sorted(r.status_code for r in responses) == [200, 401, 401, 401]
    assert calls == ["run"]


@pytest.mark.asyncio
async def test_multi_use_callback_survives_repeated_calls_across_pods(server, handlers, calls):
    pod_a = Pod(async_redis(server), handlers)
    pod_b = Pod(async_redis(server), handlers)
    url = await pod_a.provider.acreate_callback(ConversationLead(), "signature_done", single_use=False)

    async with pod_a.http() as http_a, pod_b.http() as http_b:
        assert (await http_a.get(url)).status_code == 200
        assert (await http_b.get(url)).status_code == 200
        assert (await http_b.get(url)).json() == {"status": "ok"}
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_redirect_and_post_body_with_redis(server, calls):
    async def handler(lead, params):
        calls.append(params)
        return {"ignored": True}

    pod = Pod(async_redis(server), {"h": handler}, http_verb="POST")
    url = await pod.provider.acreate_callback(ConversationLead(), "h",
                                              redirect_url="https://example.com/thanks")
    async with pod.http() as http:
        response = await http.post(url, params={"q": "1"}, json={"body_data": "x"})
    assert response.status_code == 307
    assert response.headers["location"] == "https://example.com/thanks"
    assert calls == [{"q": "1", "body_data": "x"}]


@pytest.mark.asyncio
async def test_failing_handler_does_not_leak_a_reusable_link(server):
    def boom(lead, params):
        raise RuntimeError("boom")

    pod = Pod(async_redis(server), {"boom": boom})
    url = await pod.provider.acreate_callback(ConversationLead(), "boom")
    async with pod.http() as http:
        assert (await http.get(url)).status_code == 401
        assert (await http.get(url)).status_code == 401
    assert await pod.provider.redis.keys("*callback:*") == []


@pytest.mark.asyncio
async def test_handler_missing_on_the_serving_pod_is_rejected_without_consuming(server, handlers, calls):
    pod_a = Pod(async_redis(server), handlers)
    pod_b = Pod(async_redis(server))  # does not register any handler
    url = await pod_a.provider.acreate_callback(ConversationLead(), "payment_done")

    async with pod_b.http() as http:
        assert (await http.get(url)).status_code == 401
    # Still claimable by a pod that has the handler.
    async with pod_a.http() as http:
        assert (await http.get(url)).status_code == 200
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_expired_entry_is_rejected(server, handlers):
    pod = Pod(async_redis(server), handlers)
    url = await pod.provider.acreate_callback(ConversationLead(), "payment_done")
    await pod.provider.redis.flushall()  # as if the Redis TTL had elapsed
    async with pod.http() as http:
        assert (await http.get(url)).status_code == 401


@pytest.mark.asyncio
async def test_tampered_token_is_rejected(server, handlers):
    pod = Pod(async_redis(server), handlers)
    url = await pod.provider.acreate_callback(ConversationLead(), "payment_done")
    async with pod.http() as http:
        assert (await http.get(url[:-4] + "AAAA")).status_code == 401


# --- storage layout ------------------------------------------------------------------

@pytest.mark.asyncio
async def test_redis_entry_uses_stable_keys_ttl_and_stores_only_the_handler_name(server, handlers):
    redis = async_redis(server)
    pod = Pod(redis, handlers, namespace="tenant-a")
    await pod.provider.acreate_callback(ConversationLead(), handlers["payment_done"], ttl=90,
                                        redirect_url="https://example.com")

    keys = sorted(k.decode() for k in await redis.keys("*"))
    assert len(keys) == 2
    callback_key = next(k for k in keys if ":callback:" in k)
    assert callback_key.startswith(f"{DEFAULT_CALLBACK_KEY_PREFIX}:tenant-a:callback:")
    assert f"{DEFAULT_CALLBACK_KEY_PREFIX}:tenant-a:handler:payment_done" in keys

    assert 0 < await redis.ttl(callback_key) <= 90
    assert json.loads(await redis.get(callback_key)) == {
        "handler": "payment_done",
        "redirect_url": "https://example.com",
        "single_use": True,
    }


@pytest.mark.asyncio
async def test_custom_key_prefix_and_namespaces_are_isolated(server, handlers, calls):
    pod_a = Pod(async_redis(server), handlers, key_prefix="myapp:cb", namespace="tenant-a")
    pod_b = Pod(async_redis(server), handlers, key_prefix="myapp:cb", namespace="tenant-b")
    url = await pod_a.provider.acreate_callback(ConversationLead(), "payment_done")

    assert all(k.decode().startswith("myapp:cb:tenant-a:") for k in await pod_a.provider.redis.keys("*"))
    async with pod_b.http() as http:
        assert (await http.get(url)).status_code == 401
    assert calls == []


@pytest.mark.asyncio
async def test_handler_index_outlives_its_longest_callback(server, handlers):
    pod = Pod(async_redis(server), handlers)
    await pod.provider.acreate_callback(ConversationLead(), "payment_done", ttl=600)
    await pod.provider.acreate_callback(ConversationLead(), "payment_done", ttl=30)
    ttl = await pod.provider.redis.ttl(f"{DEFAULT_CALLBACK_KEY_PREFIX}:handler:payment_done")
    assert 30 < ttl <= 600


# --- named handlers ------------------------------------------------------------------

@pytest.mark.asyncio
async def test_unregistered_closure_is_refused_with_redis(server):
    pod = Pod(async_redis(server))

    async def closure(lead, params):
        pass

    with pytest.raises(ValueError, match="named handler"):
        await pod.provider.acreate_callback(ConversationLead(), closure)
    with pytest.raises(ValueError, match="not registered"):
        await pod.provider.acreate_callback(ConversationLead(), "unknown")
    assert await pod.provider.redis.keys("*") == []


def test_decorator_registers_with_a_default_or_explicit_name():
    provider = HttpCallbackProvider()

    @provider.handler()
    def default_named(lead, params):
        pass

    @provider.handler("explicit")
    def explicit(lead, params):
        pass

    assert provider.named_handlers[f"{__name__}.test_decorator_registers_with_a_default_or_explicit_name"
                                   ".<locals>.default_named"] is default_named
    assert provider.named_handlers["explicit"] is explicit


def test_register_handler_rejects_conflicts_and_bad_input():
    provider = HttpCallbackProvider()

    def a(lead, params):
        pass

    def b(lead, params):
        pass

    provider.register_handler("name", a)
    provider.register_handler("name", a)  # idempotent
    with pytest.raises(ValueError, match="already registered"):
        provider.register_handler("name", b)
    with pytest.raises(ValueError):
        provider.register_handler("", a)
    with pytest.raises(ValueError):
        provider.register_handler("x", "not callable")
    assert provider.unregister_handler("name") is True
    assert provider.unregister_handler("name") is False


def test_in_memory_mode_accepts_registered_handler_names():
    calls = []
    provider = HttpCallbackProvider(named_handlers={"done": lambda lead, params: calls.append(params)})
    app = FastAPI()
    provider.setup(MessageGatewayContext(router=APIRouter(), webhook_url="http://testserver", app=app))
    client = TestClient(app)

    url = provider.create_callback(ConversationLead(), "done")
    assert client.get(url, params={"a": "1"}).status_code == 200
    assert calls == [{"a": "1"}]
    assert client.get(url).status_code == 401

    provider.create_callback(ConversationLead(), "done")
    assert provider.remove_callback("done") is True
    assert provider.handlers == {}


# --- removal -------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_async_remove_callback_by_handler_name_and_id(server, handlers):
    pod_a = Pod(async_redis(server), handlers)
    pod_b = Pod(async_redis(server), handlers)
    lead = ConversationLead()
    url_1 = await pod_a.provider.acreate_callback(lead, "payment_done")
    url_2 = await pod_a.provider.acreate_callback(lead, handlers["payment_done"])
    await pod_a.provider.acreate_callback(lead, "signature_done")

    # Removal on another pod cancels every link of the handler.
    assert await pod_b.provider.aremove_callback(handlers["payment_done"]) is True
    assert await pod_b.provider.aremove_callback("payment_done") is False
    async with pod_a.http() as http:
        assert (await http.get(url_1)).status_code == 401
        assert (await http.get(url_2)).status_code == 401

    [key] = await pod_a.provider.redis.keys("*:callback:*")  # the signature_done link
    callback_id = key.decode().rsplit(":", 1)[1]
    assert await pod_b.provider.aremove_callback_by_id(callback_id) is True
    assert await pod_b.provider.aremove_callback_by_id(callback_id) is False
    assert await pod_a.provider.redis.smembers(f"{DEFAULT_CALLBACK_KEY_PREFIX}:handler:signature_done") == set()
    assert await pod_b.provider.aremove_callback(lambda lead, params: None) is False


@pytest.mark.asyncio
async def test_async_api_works_without_redis():
    provider = HttpCallbackProvider()
    provider.external_url = "http://testserver"

    def handler(lead, params):
        pass

    await provider.acreate_callback(ConversationLead(), handler)
    callback_id = next(iter(provider.handlers))
    assert await provider.aremove_callback_by_id(callback_id) is True
    await provider.acreate_callback(ConversationLead(), handler)
    assert await provider.aremove_callback(handler) is True
    assert provider.handlers == {}


@pytest.mark.asyncio
async def test_sync_api_is_refused_with_an_async_client(server, handlers):
    pod = Pod(async_redis(server), handlers)
    with pytest.raises(TypeError, match="acreate_callback"):
        pod.provider.create_callback(ConversationLead(), "payment_done")
    with pytest.raises(TypeError, match="aremove_callback"):
        pod.provider.remove_callback("payment_done")
    with pytest.raises(TypeError, match="aremove_callback_by_id"):
        pod.provider.remove_callback_by_id("x")


# --- sync client keeps the synchronous API -----------------------------------------------

def test_sync_client_keeps_create_and_remove_synchronous(server, handlers, calls):
    pod_a = Pod(fakeredis.FakeRedis(server=server), handlers)
    pod_b = Pod(fakeredis.FakeRedis(server=server), handlers)
    client_b = TestClient(pod_b.app, follow_redirects=False)
    lead = ConversationLead()

    url = pod_a.provider.create_callback(lead, "signature_done")
    assert client_b.get(url).status_code == 200
    assert client_b.get(url).status_code == 401
    assert calls == [("signature_done", lead.get_session_id(), {})]

    url = pod_a.provider.create_callback(lead, handlers["signature_done"])
    assert pod_b.provider.remove_callback(handlers["signature_done"]) is True
    assert client_b.get(url).status_code == 401

    pod_a.provider.create_callback(lead, "signature_done")
    key = next(k.decode() for k in pod_a.provider.redis.keys("*:callback:*"))
    assert pod_b.provider.remove_callback_by_id(key.rsplit(":", 1)[1]) is True
    assert pod_b.provider.remove_callback_by_id(key.rsplit(":", 1)[1]) is False
    assert pod_a.provider.redis.keys("*:callback:*") == []


# --- GETDEL fallback -------------------------------------------------------------------

@pytest.mark.asyncio
async def test_getdel_falls_back_to_lua_on_redis_without_getdel(server, handlers, calls):
    redis = async_redis(server)

    async def no_getdel(key):
        raise ResponseError("unknown command 'getdel', with args beginning with: 'key'")

    redis.getdel = no_getdel
    pod = Pod(redis, handlers)
    url = await pod.provider.acreate_callback(ConversationLead(), "payment_done")

    async with pod.http() as http:
        assert (await http.get(url)).status_code == 200
        assert (await http.get(url)).status_code == 401
    assert pod.provider._getdel_supported is False
    assert len(calls) == 1

    # Concurrent claims through the script stay one-shot.
    url = await pod.provider.acreate_callback(ConversationLead(), "payment_done")
    async with pod.http() as http:
        responses = await asyncio.gather(*(http.get(url) for _ in range(4)))
    assert sorted(r.status_code for r in responses) == [200, 401, 401, 401]


@pytest.mark.asyncio
async def test_other_redis_errors_are_not_swallowed_by_the_getdel_fallback(server, handlers):
    redis = async_redis(server)

    async def broken(key):
        raise ResponseError("WRONGTYPE Operation against a key holding the wrong kind of value")

    redis.getdel = broken
    pod = Pod(redis, handlers)
    url = await pod.provider.acreate_callback(ConversationLead(), "payment_done")
    async with pod.http() as http:
        assert (await http.get(url)).status_code == 401
    assert pod.provider._getdel_supported is True


def test_string_encryption_key_is_accepted():
    provider = HttpCallbackProvider(secret_key=SECRET_KEY, encryption_key=ENCRYPTION_KEY.decode())
    assert provider.encryption_key == ENCRYPTION_KEY
