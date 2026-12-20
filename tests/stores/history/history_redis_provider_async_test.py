import asyncio
import pytest
import pytest_asyncio
import fakeredis.aioredis
from cel.stores.common.key_value_store import ListStore
from cel.stores.common.list_redis_store_async import ListRedisStoreAsync
from cel.stores.history.history_redis_provider_async import (
    DEFAULT_TTL_SECONDS,
    RedisHistoryProviderAsync,
)


@pytest_asyncio.fixture()
async def client():
    return fakeredis.aioredis.FakeRedis()


@pytest.fixture
def store(client) -> ListRedisStoreAsync:
    return ListRedisStoreAsync(client)


def _msgs(n):
    return [{"role": "user", "content": f"m{i}"} for i in range(n)]


async def _fill(provider: RedisHistoryProviderAsync, n: int, ttl=None):
    for msg in _msgs(n):
        await provider.append_to_history("lead", msg, ttl=ttl)


def _spy_pipeline(client, monkeypatch) -> dict:
    """Record LTRIM calls queued on pipelines created by the client."""
    calls = {"ltrim": []}
    original_pipeline = client.pipeline

    def pipeline(*args, **kwargs):
        pipe = original_pipeline(*args, **kwargs)
        original_ltrim = pipe.ltrim

        def ltrim(*a, **kw):
            calls["ltrim"].append(a)
            return original_ltrim(*a, **kw)

        pipe.ltrim = ltrim
        return pipe

    monkeypatch.setattr(client, "pipeline", pipeline)
    return calls


def _forbid(client, monkeypatch, *names):
    for name in names:
        async def forbidden(*args, _name=name, **kwargs):
            raise AssertionError(f"{_name} must not be called")
        monkeypatch.setattr(client, name, forbidden)


def test_default_ttl_is_30_days(store):
    assert DEFAULT_TTL_SECONDS == 2_592_000
    assert RedisHistoryProviderAsync(store).ttl == DEFAULT_TTL_SECONDS


@pytest.mark.asyncio
async def test_append_applies_default_ttl(store, client):
    provider = RedisHistoryProviderAsync(store)
    await provider.append_to_history("lead", {"content": "hi"})
    ttl = await client.ttl(provider.get_key("lead"))
    assert DEFAULT_TTL_SECONDS - 5 <= ttl <= DEFAULT_TTL_SECONDS


@pytest.mark.asyncio
async def test_append_applies_custom_ttl(store, client):
    provider = RedisHistoryProviderAsync(store, ttl=300)
    await provider.append_to_history("lead", {"content": "hi"})
    assert 295 <= await client.ttl(provider.get_key("lead")) <= 300


@pytest.mark.asyncio
async def test_per_call_ttl_overrides_default(store, client):
    provider = RedisHistoryProviderAsync(store, ttl=300)
    await provider.append_to_history("lead", {"content": "hi"}, ttl=45)
    assert 40 <= await client.ttl(provider.get_key("lead")) <= 45


@pytest.mark.asyncio
async def test_ttl_none_opts_out(store, client):
    provider = RedisHistoryProviderAsync(store, ttl=None)
    await provider.append_to_history("lead", {"content": "hi"})
    assert await client.ttl(provider.get_key("lead")) == -1


@pytest.mark.asyncio
async def test_per_call_ttl_with_opt_out_default(store, client):
    provider = RedisHistoryProviderAsync(store, ttl=None)
    await provider.append_to_history("lead", {"content": "hi"}, ttl=30)
    assert 25 <= await client.ttl(provider.get_key("lead")) <= 30


@pytest.mark.asyncio
async def test_clear_history_keeps_last_n_in_order_with_ltrim(store, client, monkeypatch):
    provider = RedisHistoryProviderAsync(store)
    await _fill(provider, 10)

    calls = _spy_pipeline(client, monkeypatch)
    _forbid(client, monkeypatch, "delete", "rpush")

    await provider.clear_history("lead", keep_last_messages=3)

    assert calls["ltrim"] == [(provider.get_key("lead"), -3, -1)]
    assert await provider.get_history("lead") == _msgs(10)[-3:]


@pytest.mark.asyncio
async def test_clear_history_keep_more_than_length_keeps_all(store):
    provider = RedisHistoryProviderAsync(store)
    await _fill(provider, 4)
    await provider.clear_history("lead", keep_last_messages=10)
    assert await provider.get_history("lead") == _msgs(4)


@pytest.mark.asyncio
async def test_clear_history_preserves_existing_ttl(store, client):
    provider = RedisHistoryProviderAsync(store, ttl=5000)
    await _fill(provider, 6, ttl=100)

    await provider.clear_history("lead", keep_last_messages=2)

    assert 95 <= await client.ttl(provider.get_key("lead")) <= 100
    assert await provider.get_history("lead") == _msgs(6)[-2:]


@pytest.mark.asyncio
async def test_clear_history_sets_ttl_when_key_has_none(store, client):
    provider = RedisHistoryProviderAsync(store, ttl=None)
    await _fill(provider, 5)
    assert await client.ttl(provider.get_key("lead")) == -1

    provider.ttl = 600
    await provider.clear_history("lead", keep_last_messages=2)

    assert 595 <= await client.ttl(provider.get_key("lead")) <= 600


@pytest.mark.asyncio
async def test_clear_history_opt_out_keeps_key_persistent(store, client):
    provider = RedisHistoryProviderAsync(store, ttl=None)
    await _fill(provider, 5)
    await provider.clear_history("lead", keep_last_messages=2)
    assert await client.ttl(provider.get_key("lead")) == -1


@pytest.mark.asyncio
async def test_clear_history_on_missing_key(store, client):
    provider = RedisHistoryProviderAsync(store)
    await provider.clear_history("lead", keep_last_messages=3)
    assert await client.exists(provider.get_key("lead")) == 0
    assert await provider.get_history("lead") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("keep", [None, 0, -1])
async def test_clear_history_without_keep_deletes_key(store, client, keep):
    provider = RedisHistoryProviderAsync(store)
    await _fill(provider, 3)
    await provider.clear_history("lead", keep_last_messages=keep)
    assert await client.exists(provider.get_key("lead")) == 0


@pytest.mark.asyncio
async def test_clear_history_does_not_drop_concurrent_appends(store):
    provider = RedisHistoryProviderAsync(store)
    await _fill(provider, 10)
    late = {"role": "user", "content": "late"}

    await asyncio.gather(
        provider.clear_history("lead", keep_last_messages=3),
        provider.append_to_history("lead", late),
    )

    history = await provider.get_history("lead")
    assert late in history
    assert len(history) <= 4


@pytest.mark.asyncio
async def test_list_store_trim_respects_key_prefix(client):
    store = ListRedisStoreAsync(client, key_prefix="p")
    for i in range(5):
        await store.list_append("k", i)
    await store.list_trim_last("k", 2, ttl=50)
    assert await store.list_get("k") == [3, 4]
    assert 45 <= await client.ttl("p:k") <= 50


@pytest.mark.asyncio
async def test_list_store_append_sets_ttl_atomically(client):
    store = ListRedisStoreAsync(client)
    await store.list_append("k", "v", ttl=20)
    assert 15 <= await client.ttl("k") <= 20
    await store.list_append("k2", "v")
    assert await client.ttl("k2") == -1


class _MemoryListStore(ListStore):
    def __init__(self):
        self.data = {}

    async def list_append(self, key, value, ttl=None):
        self.data.setdefault(key, []).append(value)

    async def list_clear(self, key):
        self.data.pop(key, None)

    async def list_get(self, key):
        return list(self.data.get(key, []))

    async def list_get_last(self, key, count: int):
        return list(self.data.get(key, []))[-count:]


@pytest.mark.asyncio
async def test_base_list_store_trim_fallback():
    store = _MemoryListStore()
    provider = RedisHistoryProviderAsync(store)
    await _fill(provider, 5)
    await provider.clear_history("lead", keep_last_messages=2)
    assert await provider.get_history("lead") == _msgs(5)[-2:]
    await provider.clear_history("lead")
    assert await provider.get_history("lead") == []
