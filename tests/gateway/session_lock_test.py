import asyncio

import fakeredis
import pytest

from cel.gateway import (
    BaseSessionLockProvider,
    InMemorySessionLockProvider,
    RedisSessionLockProvider,
    SessionLockHandle,
    SessionLockTimeoutError,
    build_session_lock_key,
)
from cel.gateway.model.conversation_lead import ConversationLead


class Lead(ConversationLead):
    def __init__(self, session_id, metadata=None, partner_id=None):
        super().__init__(metadata=metadata, connector_name="test")
        self.session_id = session_id
        if partner_id is not None:
            self.partner_id = partner_id

    def get_session_id(self):
        return self.session_id


def redis_provider(client=None, **kwargs):
    kwargs.setdefault("acquire_timeout_s", 2.0)
    kwargs.setdefault("retry_interval_s", 0.01)
    kwargs.setdefault("max_retry_interval_s", 0.02)
    return RedisSessionLockProvider(redis=client or fakeredis.aioredis.FakeRedis(), **kwargs)


async def assert_mutual_exclusion(provider: BaseSessionLockProvider):
    active = 0
    max_active = 0
    order = []

    async def worker(i):
        nonlocal active, max_active
        async with provider.lock("s1"):
            active += 1
            max_active = max(max_active, active)
            order.append(("start", i))
            await asyncio.sleep(0.02)
            order.append(("end", i))
            active -= 1

    await asyncio.gather(*(worker(i) for i in range(5)))
    assert max_active == 1
    # every start is immediately followed by its own end
    for idx in range(0, len(order), 2):
        assert order[idx][0] == "start" and order[idx + 1] == ("end", order[idx][1])


# --- InMemorySessionLockProvider -------------------------------------------

@pytest.mark.asyncio
async def test_in_memory_serializes_same_key():
    await assert_mutual_exclusion(InMemorySessionLockProvider())


@pytest.mark.asyncio
async def test_in_memory_different_keys_run_concurrently():
    provider = InMemorySessionLockProvider()
    h1 = await provider.acquire("a")
    h2 = await asyncio.wait_for(provider.acquire("b"), timeout=0.5)
    assert len(provider) == 2
    await provider.release(h1)
    await provider.release(h2)


@pytest.mark.asyncio
async def test_in_memory_idle_locks_are_cleaned_up():
    provider = InMemorySessionLockProvider()
    for i in range(50):
        async with provider.lock(f"session-{i}"):
            pass
    assert len(provider) == 0

    await assert_mutual_exclusion(provider)
    assert len(provider) == 0


@pytest.mark.asyncio
async def test_in_memory_timeout_raises_and_cleans_waiter():
    provider = InMemorySessionLockProvider(acquire_timeout_s=0.05)
    handle = await provider.acquire("s1")
    with pytest.raises(SessionLockTimeoutError) as exc:
        await provider.acquire("s1")
    assert isinstance(exc.value, TimeoutError)
    assert exc.value.lock_key == "s1"
    await provider.release(handle)
    assert len(provider) == 0


@pytest.mark.asyncio
async def test_in_memory_cancelled_waiter_is_cleaned_up():
    provider = InMemorySessionLockProvider(acquire_timeout_s=None)
    handle = await provider.acquire("s1")
    waiter = asyncio.create_task(provider.acquire("s1"))
    await asyncio.sleep(0.01)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    await provider.release(handle)
    assert len(provider) == 0


@pytest.mark.asyncio
async def test_in_memory_release_on_exception_and_double_release():
    provider = InMemorySessionLockProvider()
    with pytest.raises(RuntimeError):
        async with provider.lock("s1") as handle:
            raise RuntimeError("boom")
    assert len(provider) == 0
    assert await provider.release(handle) is False
    async with provider.lock("s1"):
        pass


# --- RedisSessionLockProvider ----------------------------------------------

def test_redis_requires_client_or_url():
    with pytest.raises(ValueError):
        RedisSessionLockProvider()


def test_redis_rejects_renew_interval_not_lower_than_ttl():
    with pytest.raises(ValueError):
        redis_provider(ttl_ms=100, renew_interval_ms=100)


def test_redis_default_renew_interval_is_a_third_of_ttl():
    assert redis_provider(ttl_ms=30_000).renew_interval_ms == 10_000


@pytest.mark.asyncio
async def test_redis_acquire_uses_set_nx_px_with_unique_owner_token():
    client = fakeredis.aioredis.FakeRedis()
    calls = []
    original_set = client.set

    async def spy_set(*args, **kwargs):
        calls.append((args, kwargs))
        return await original_set(*args, **kwargs)

    client.set = spy_set
    provider = redis_provider(client, ttl_ms=5_000)

    h1 = await provider.acquire("s1")
    h2 = await provider.acquire("s2")
    try:
        (key, token), kwargs = calls[0]
        assert key == "cel:session_lock:s1"
        assert token == h1.token and len(token) == 32
        assert kwargs == {"nx": True, "px": 5_000}
        assert h1.token != h2.token
        assert await client.get("cel:session_lock:s1") == h1.token.encode()
        assert 0 < await client.pttl("cel:session_lock:s1") <= 5_000
    finally:
        await provider.release(h1)
        await provider.release(h2)


@pytest.mark.asyncio
async def test_redis_custom_prefix():
    client = fakeredis.aioredis.FakeRedis()
    provider = redis_provider(client, key_prefix="myapp:lock:")
    async with provider.lock("s1"):
        assert await client.exists("myapp:lock:s1")
    assert not await client.exists("myapp:lock:s1")


@pytest.mark.asyncio
async def test_redis_mutual_exclusion_same_key():
    await assert_mutual_exclusion(redis_provider())


@pytest.mark.asyncio
async def test_redis_mutual_exclusion_across_clients_sharing_a_server():
    server = fakeredis.FakeServer()
    pod_a = redis_provider(fakeredis.aioredis.FakeRedis(server=server), acquire_timeout_s=0.1)
    pod_b = redis_provider(fakeredis.aioredis.FakeRedis(server=server), acquire_timeout_s=0.1)

    handle = await pod_a.acquire("s1")
    with pytest.raises(SessionLockTimeoutError):
        await pod_b.acquire("s1")
    await pod_a.release(handle)

    handle = await pod_b.acquire("s1")
    await pod_b.release(handle)


@pytest.mark.asyncio
async def test_redis_waiter_acquires_after_release():
    provider = redis_provider()
    handle = await provider.acquire("s1")
    waiter = asyncio.create_task(provider.acquire("s1"))
    await asyncio.sleep(0.05)
    assert not waiter.done()
    await provider.release(handle)
    second = await asyncio.wait_for(waiter, timeout=1)
    assert second.token != handle.token
    await provider.release(second)


@pytest.mark.asyncio
async def test_redis_timeout_raises_session_lock_timeout_error():
    provider = redis_provider(acquire_timeout_s=0.1)
    handle = await provider.acquire("s1")
    loop = asyncio.get_running_loop()
    started = loop.time()
    with pytest.raises(SessionLockTimeoutError) as exc:
        await provider.acquire("s1")
    elapsed = loop.time() - started
    # 0.095 tolerance: uvloop ms clock granularity + IEEE-754 float rounding
    assert 0.095 <= elapsed < 1
    assert exc.value.lock_key == "s1"
    assert exc.value.timeout_s == 0.1
    await provider.release(handle)


@pytest.mark.asyncio
async def test_redis_release_with_wrong_token_does_not_delete_lock():
    client = fakeredis.aioredis.FakeRedis()
    provider = redis_provider(client)
    handle = await provider.acquire("s1")

    forged = SessionLockHandle(lock_key=handle.lock_key, token="not-the-owner")
    assert await provider.release(forged) is False
    assert await client.get(handle.lock_key) == handle.token.encode()

    assert await provider.release(handle) is True
    assert not await client.exists(handle.lock_key)
    assert await provider.release(handle) is False


@pytest.mark.asyncio
async def test_redis_expired_lock_is_not_released_from_new_owner():
    client = fakeredis.aioredis.FakeRedis()
    # Renewal far in the future: the lock expires while "slow worker" holds it.
    provider = redis_provider(client, ttl_ms=100, renew_interval_ms=99)
    slow = await provider.acquire("s1")
    slow._watchdog.cancel()
    await asyncio.sleep(0.15)
    assert not await client.exists(slow.lock_key)

    fast = await provider.acquire("s1")
    assert await provider.release(slow) is False
    assert await client.get(fast.lock_key) == fast.token.encode()
    await provider.release(fast)


@pytest.mark.asyncio
async def test_redis_watchdog_keeps_lock_alive_past_ttl():
    client = fakeredis.aioredis.FakeRedis()
    provider = redis_provider(client, ttl_ms=150)
    handle = await provider.acquire("s1")
    await asyncio.sleep(0.6)  # 4x the TTL
    assert await client.get(handle.lock_key) == handle.token.encode()
    assert handle.lost is False

    watchdog = handle._watchdog
    assert await provider.release(handle) is True
    assert watchdog.done()
    assert handle._watchdog is None
    assert not await client.exists(handle.lock_key)


@pytest.mark.asyncio
async def test_redis_watchdog_marks_lock_lost_when_owner_changes():
    client = fakeredis.aioredis.FakeRedis()
    provider = redis_provider(client, ttl_ms=150)
    handle = await provider.acquire("s1")
    await client.set(handle.lock_key, "someone-else", px=10_000)
    await asyncio.sleep(0.12)
    assert handle.lost is True
    assert handle._watchdog.done()
    # the other owner's TTL was not extended, and its key is not released
    assert await client.pttl(handle.lock_key) <= 10_000
    assert await provider.release(handle) is False
    assert await client.get(handle.lock_key) == b"someone-else"


@pytest.mark.asyncio
async def test_redis_lock_released_and_watchdog_cancelled_on_exception():
    client = fakeredis.aioredis.FakeRedis()
    provider = redis_provider(client)
    with pytest.raises(RuntimeError):
        async with provider.lock("s1") as handle:
            watchdog = handle._watchdog
            raise RuntimeError("boom")
    assert watchdog.cancelled()
    assert not await client.exists(handle.lock_key)


@pytest.mark.asyncio
async def test_redis_release_when_cancelled_while_holding():
    client = fakeredis.aioredis.FakeRedis()
    provider = redis_provider(client)
    entered = asyncio.Event()
    holder = {}

    async def work():
        async with provider.lock("s1") as handle:
            holder["handle"] = handle
            entered.set()
            await asyncio.sleep(10)

    task = asyncio.create_task(work())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert holder["handle"].released
    assert not await client.exists(holder["handle"].lock_key)


@pytest.mark.asyncio
async def test_redis_release_error_is_logged_not_raised():
    client = fakeredis.aioredis.FakeRedis()
    provider = redis_provider(client)
    handle = await provider.acquire("s1")

    from redis.exceptions import ConnectionError as RedisConnectionError

    async def broken(*args, **kwargs):
        raise RedisConnectionError("down")

    provider._release_script = broken
    assert await provider.release(handle) is False


# --- lock key granularity ----------------------------------------------------

def test_key_defaults_to_session_id():
    assert build_session_lock_key(Lead("chat-1", metadata={"partner_id": "p1"})) == "chat-1"


def test_key_includes_partner_id_from_metadata():
    lead = Lead("chat-1", metadata={"partner_id": "p1"})
    assert build_session_lock_key(lead, include_partner_id=True) == "p1:chat-1"


def test_key_includes_partner_id_from_attribute():
    lead = Lead("chat-1", metadata={"partner_id": "ignored"}, partner_id="p2")
    assert build_session_lock_key(lead, include_partner_id=True) == "p2:chat-1"


def test_key_without_partner_id_falls_back_to_session_id():
    assert build_session_lock_key(Lead("chat-1"), include_partner_id=True) == "chat-1"
    assert build_session_lock_key(Lead("chat-1", metadata={"partner_id": ""}),
                                  include_partner_id=True) == "chat-1"


def test_same_session_different_partners_get_different_keys():
    a = build_session_lock_key(Lead("chat-1", metadata={"partner_id": "p1"}), include_partner_id=True)
    b = build_session_lock_key(Lead("chat-1", metadata={"partner_id": "p2"}), include_partner_id=True)
    assert a != b


def test_custom_lock_key_fn_overrides_default():
    lead = Lead("chat-1", metadata={"tenant": "t9"})
    key = build_session_lock_key(lead, include_partner_id=True,
                                 lock_key_fn=lambda ld: f"{ld.metadata['tenant']}/{ld.get_session_id()}")
    assert key == "t9/chat-1"


def test_empty_keys_are_rejected():
    with pytest.raises(ValueError):
        build_session_lock_key(Lead("chat-1"), lock_key_fn=lambda ld: "")
    with pytest.raises(ValueError):
        build_session_lock_key(Lead(None))
