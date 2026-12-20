"""SCL-03: ChatwootMiddleware deprecation, configurable webhook token and shared agent assignments."""
import asyncio
import warnings

import fakeredis
import httpx
import pytest
from fastapi import FastAPI

import cel.middlewares.chatwoot.middleware as chatwoot_module
from cel.connectors.telegram.model.telegram_lead import TelegramLead
from cel.gateway.model.conversation_lead import ConversationLead
from cel.gateway.model.conversation_peer import ConversationPeer
from cel.gateway.model.message import Message
from cel.middlewares.chatwoot.assignment_store import (
    DEFAULT_ASSIGNMENT_KEY_PREFIX,
    DEFAULT_ASSIGNMENT_TTL_SECONDS,
    ChatwootAssignmentStore,
    InMemoryChatwootAssignmentStore,
    RedisChatwootAssignmentStore,
)
from cel.middlewares.chatwoot.middleware import ChatwootMiddleware
from cel.middlewares.chatwoot.model import ChatwootConversationRef

TOKEN = "test-chatwoot-token"


class Lead(ConversationLead):
    def __init__(self, session_id):
        super().__init__(conversation_from=ConversationPeer(name="Ana", id=session_id, phone=None,
                                                            avatarUrl=None, email=None))
        self.session_id = session_id

    def get_session_id(self):
        return self.session_id


class FakeMessage(Message):
    def is_voice_message(self):
        return False


class FakeConversationManager:
    """Stands in for the Chatwoot API client: no network."""

    def __init__(self, conversations=None):
        self.conversations = conversations or {}
        self.mirrored = []

    async def get_conversation(self, identifier):
        return self.conversations.get(identifier)

    def get_conversation_by_id(self, conversation_id):
        return next((c for c in self.conversations.values() if c.id == conversation_id), None)

    async def send_incoming_text_message(self, contact, text):
        self.mirrored.append((contact.identifier, text))


def make_middleware(**kwargs):
    kwargs.setdefault("security_token", TOKEN)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        middleware = ChatwootMiddleware(base_url="https://chatwoot.test", access_key="test-access-key",
                                        account_id="1", inbox_name="test-inbox", **kwargs)
    middleware.conversation_manager = FakeConversationManager()
    return middleware


def assignment_payload(conversation_id, identifier=None, assigned=True, in_messages=True):
    change = {"assignee_id": {"previous_value": None if assigned else 7,
                              "current_value": 7 if assigned else None}}
    payload = {"event": "conversation_updated", "id": conversation_id, "changed_attributes": [change]}
    if in_messages:
        payload["messages"] = [{"conversation_id": conversation_id}]
    if identifier:
        payload["meta"] = {"sender": {"identifier": identifier}}
    return payload


async def accepts(middleware, session_id, text="hola"):
    message = FakeMessage(lead=Lead(session_id), text=text)
    return await middleware.incoming_message(message, None, None)


# --- deprecation -------------------------------------------------------------------

def test_instantiation_emits_a_deprecation_warning():
    with pytest.warns(DeprecationWarning, match="ChatwootMiddleware is deprecated.*roadmap") as record:
        ChatwootMiddleware(base_url="https://chatwoot.test", access_key="k", account_id="1",
                           inbox_name="inbox", security_token=TOKEN)
    assert record[0].filename == __file__


def test_docstrings_document_the_deprecation():
    assert "deprecated" in ChatwootMiddleware.__doc__.lower()
    assert "roadmap" in chatwoot_module.__doc__


# --- security token ----------------------------------------------------------------

@pytest.mark.asyncio
async def test_configured_token_is_used_in_the_webhook_url():
    middleware = make_middleware()
    endpoint = await middleware.setup_routes(FastAPI())
    assert endpoint == f"/middleware/chatwoot/messages/{TOKEN}"


def test_random_token_when_not_configured_is_unique_and_url_safe():
    tokens = {make_middleware(security_token=None).security_token for _ in range(3)}
    assert len(tokens) == 3
    assert all(chatwoot_module._URL_SAFE_TOKEN.fullmatch(t) and len(t) >= 32 for t in tokens)


@pytest.mark.parametrize("bad", ["", "has space", "a/b", "tok?en", 123])
def test_invalid_tokens_are_rejected(bad):
    with pytest.raises(ValueError, match="security_token"):
        make_middleware(security_token=bad)


def test_token_check_uses_constant_time_comparison(monkeypatch):
    calls = []
    real = chatwoot_module.hmac.compare_digest

    def spy(a, b):
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(chatwoot_module.hmac, "compare_digest", spy)
    middleware = make_middleware()
    assert middleware.is_valid_security_token(TOKEN) is True
    assert middleware.is_valid_security_token("wrong") is False
    assert middleware.is_valid_security_token(None) is False
    assert calls == [(TOKEN.encode(), TOKEN.encode()), (b"wrong", TOKEN.encode())]


@pytest.mark.asyncio
async def test_webhook_rejects_wrong_tokens_and_accepts_the_configured_one():
    middleware = make_middleware()
    app = FastAPI()
    await middleware.setup_routes(app)
    payload = assignment_payload(42, identifier="s1")

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as http:
        wrong = await http.post("/middleware/chatwoot/messages/not-the-token", json=payload)
        assert wrong.status_code == 401
        assert await middleware.assignment_store.is_assigned(identifier="s1") is False

        right = await http.post(f"/middleware/chatwoot/messages/{TOKEN}", json=payload)
        assert right.status_code == 200
        assert right.json() == {"status": "ok"}
    assert await middleware.assignment_store.is_assigned(identifier="s1") is True


# --- store selection -----------------------------------------------------------------

def test_in_memory_store_is_the_default():
    middleware = make_middleware()
    assert isinstance(middleware.assignment_store, InMemoryChatwootAssignmentStore)
    assert middleware.assignment_store.ttl_seconds == DEFAULT_ASSIGNMENT_TTL_SECONDS


def test_redis_client_selects_the_redis_store_with_its_settings():
    redis = fakeredis.aioredis.FakeRedis()
    middleware = make_middleware(redis=redis, assignment_key_prefix="app:cw", assignment_namespace="tenant-a",
                                 assignment_ttl_seconds=60)
    store = middleware.assignment_store
    assert isinstance(store, RedisChatwootAssignmentStore)
    assert (store.redis, store.key_prefix, store.namespace, store.ttl_seconds) == (redis, "app:cw", "tenant-a", 60)


def test_custom_store_overrides_redis():
    custom = InMemoryChatwootAssignmentStore()
    middleware = make_middleware(redis=fakeredis.aioredis.FakeRedis(), assignment_store=custom)
    assert middleware.assignment_store is custom
    with pytest.raises(AssertionError):
        make_middleware(assignment_store=object())


# --- in-memory store ---------------------------------------------------------------------

@pytest.mark.asyncio
async def test_in_memory_store_assign_unassign_and_expiry(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr("cel.middlewares.chatwoot.assignment_store.time.monotonic", lambda: now[0])
    store = InMemoryChatwootAssignmentStore(ttl_seconds=10)

    await store.set_assigned(42, identifier="s1")
    assert await store.is_assigned(conversation_id=42)
    assert await store.is_assigned(identifier="s1")
    assert not await store.is_assigned(conversation_id=43, identifier="s2")
    assert not await store.is_assigned()

    await store.set_assigned(42, identifier="s1", assigned=False)
    assert not await store.is_assigned(conversation_id=42, identifier="s1")

    await store.set_assigned(42, identifier="s1")
    now[0] += 11
    assert not await store.is_assigned(conversation_id=42, identifier="s1")
    assert store._expires_at == {}


@pytest.mark.asyncio
async def test_in_memory_store_without_ttl_never_expires(monkeypatch):
    now = [0.0]
    monkeypatch.setattr("cel.middlewares.chatwoot.assignment_store.time.monotonic", lambda: now[0])
    store = InMemoryChatwootAssignmentStore(ttl_seconds=None)
    await store.set_assigned(1)
    now[0] += 10 ** 9
    assert await store.is_assigned(conversation_id=1)


# --- redis store -------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_redis_store_keys_ttl_and_unassign():
    redis = fakeredis.aioredis.FakeRedis()
    store = RedisChatwootAssignmentStore(redis, namespace="tenant-a", ttl_seconds=120)

    await store.set_assigned(42, identifier="telegram:abc:1")
    keys = sorted(k.decode() for k in await redis.keys("*"))
    assert keys == [f"{DEFAULT_ASSIGNMENT_KEY_PREFIX}:tenant-a:contact:telegram:abc:1",
                    f"{DEFAULT_ASSIGNMENT_KEY_PREFIX}:tenant-a:conversation:42"]
    for key in keys:
        assert 0 < await redis.ttl(key) <= 120

    assert await store.is_assigned(identifier="telegram:abc:1")
    assert await store.is_assigned(conversation_id=42)
    assert not await store.is_assigned()

    await store.set_assigned(42, identifier="telegram:abc:1", assigned=False)
    assert await redis.keys("*") == []
    await store.set_assigned(None, identifier=None, assigned=True)  # nothing to record
    assert await redis.keys("*") == []


@pytest.mark.asyncio
async def test_redis_store_namespaces_are_isolated_and_ttl_can_be_disabled():
    redis = fakeredis.aioredis.FakeRedis()
    tenant_a = RedisChatwootAssignmentStore(redis, namespace="a", ttl_seconds=None)
    tenant_b = RedisChatwootAssignmentStore(redis, namespace="b")
    await tenant_a.set_assigned(1, identifier="s1")
    assert not await tenant_b.is_assigned(conversation_id=1, identifier="s1")
    assert await redis.ttl(f"{DEFAULT_ASSIGNMENT_KEY_PREFIX}:a:conversation:1") == -1


def test_redis_store_validates_arguments():
    with pytest.raises(ValueError):
        RedisChatwootAssignmentStore(None)
    with pytest.raises(ValueError):
        RedisChatwootAssignmentStore(fakeredis.aioredis.FakeRedis(), ttl_seconds=0)
    assert issubclass(RedisChatwootAssignmentStore, ChatwootAssignmentStore)


# --- middleware behaviour -------------------------------------------------------------------

@pytest.mark.asyncio
async def test_single_pod_in_memory_fallback_keeps_the_previous_behaviour():
    middleware = make_middleware()
    conversation = ChatwootConversationRef(id=42, identifier="s1", updated_at=0)
    middleware.conversation_manager.conversations["s1"] = conversation

    assert await accepts(middleware, "s1") is True

    # The payload has no contact identifier: it is resolved from the local conversation.
    await middleware.process_webhook(assignment_payload(42))
    assert conversation.assigned is True
    assert await accepts(middleware, "s1") is False
    assert await accepts(middleware, "s2") is True

    await middleware.process_webhook(assignment_payload(42, assigned=False))
    assert conversation.assigned is False
    assert await accepts(middleware, "s1") is True
    await asyncio.sleep(0)
    assert ("s1", "hola") in middleware.conversation_manager.mirrored


@pytest.mark.asyncio
async def test_assignment_received_by_one_pod_is_honoured_by_another():
    server = fakeredis.FakeServer()
    pod_a = make_middleware(redis=fakeredis.aioredis.FakeRedis(server=server))
    pod_b = make_middleware(redis=fakeredis.aioredis.FakeRedis(server=server))

    # Pod B never saw the conversation: only the shared store can tell.
    await pod_a.process_webhook(assignment_payload(42, identifier="s1"))
    assert await accepts(pod_b, "s1") is False
    assert await accepts(pod_b, "s2") is True

    await pod_b.process_webhook(assignment_payload(42, identifier="s1", assigned=False))
    assert await accepts(pod_a, "s1") is True
    assert await accepts(pod_b, "s1") is True


@pytest.mark.asyncio
async def test_assignment_by_conversation_id_is_found_through_the_local_conversation():
    server = fakeredis.FakeServer()
    pod_a = make_middleware(redis=fakeredis.aioredis.FakeRedis(server=server))
    pod_b = make_middleware(redis=fakeredis.aioredis.FakeRedis(server=server))
    pod_b.conversation_manager.conversations["s1"] = ChatwootConversationRef(id=42, identifier="s1",
                                                                             updated_at=0)

    # No identifier anywhere in the payload and pod A does not know the conversation.
    await pod_a.process_webhook(assignment_payload(42, in_messages=False))
    assert await accepts(pod_b, "s1") is False


@pytest.mark.asyncio
async def test_identifier_is_read_from_the_celai_lead_attribute():
    lead = TelegramLead(chat_id="9", connector_name="telegram:test")
    payload = assignment_payload(9)
    payload["custom_attributes"] = {"celai_lead": ConversationLead.serialize(lead)}
    middleware = make_middleware()
    assert middleware._contact_identifier_of(payload, 9) == "telegram:test:9"

    payload["custom_attributes"] = {"celai_lead": ConversationLead.serialize(Lead("unregistered"))}
    assert middleware._contact_identifier_of(payload, 9) is None


@pytest.mark.asyncio
async def test_non_assignment_updates_are_ignored():
    middleware = make_middleware()
    await middleware.process_webhook({"event": "conversation_updated", "id": 1,
                                      "changed_attributes": [{"status": {"current_value": "open"}}]})
    await middleware.process_webhook({"event": "conversation_updated", "changed_attributes": [
        {"assignee_id": {"previous_value": None, "current_value": 3}}]})  # no conversation id
    await middleware.process_webhook(assignment_payload(1, identifier="s1", assigned=False))
    assert not await middleware.assignment_store.is_assigned(conversation_id=1, identifier="s1")
    assert middleware.assignment_store._expires_at == {}
