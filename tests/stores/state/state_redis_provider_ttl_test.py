import pytest
import fakeredis
import fakeredis.aioredis
from cel.stores.state import state_redis_provider
from cel.stores.state.state_redis_provider import (
    DEFAULT_TTL_SECONDS,
    RedisChatStateProvider,
)


@pytest.fixture(params=["sync", "async"])
def client(request):
    if request.param == "sync":
        return fakeredis.FakeRedis()
    return fakeredis.aioredis.FakeRedis()


async def _ttl(provider: RedisChatStateProvider, key: str) -> int:
    return await provider._run(provider.client.ttl, key)


async def _set_raw(provider: RedisChatStateProvider, key: str):
    await provider._run(provider.client.hset, key, "k", '"v"')


def _record_calls(provider: RedisChatStateProvider, monkeypatch, name: str) -> list:
    calls = []
    original = getattr(provider.client, name)
    if provider.is_async:
        async def wrapper(*args, **kwargs):
            calls.append(args)
            return await original(*args, **kwargs)
    else:
        def wrapper(*args, **kwargs):
            calls.append(args)
            return original(*args, **kwargs)
    monkeypatch.setattr(provider.client, name, wrapper)
    return calls


def _forbid_keys(provider: RedisChatStateProvider, monkeypatch):
    def keys(*args, **kwargs):
        raise AssertionError("KEYS must never be called")
    monkeypatch.setattr(provider.client, "keys", keys)


def test_default_ttl_is_30_days():
    assert DEFAULT_TTL_SECONDS == 2_592_000
    provider = RedisChatStateProvider(fakeredis.aioredis.FakeRedis())
    assert provider.default_ttl == DEFAULT_TTL_SECONDS


@pytest.mark.asyncio
async def test_set_key_value_applies_default_ttl(client):
    provider = RedisChatStateProvider(client, "s")
    await provider.set_key_value("lead", "k", "v")
    ttl = await _ttl(provider, provider.get_key("lead"))
    assert DEFAULT_TTL_SECONDS - 5 <= ttl <= DEFAULT_TTL_SECONDS


@pytest.mark.asyncio
async def test_set_store_applies_default_ttl(client):
    provider = RedisChatStateProvider(client, "s")
    await provider.set_store("lead", {"a": 1, "b": {"c": 2}})
    assert await provider.get_store("lead") == {"a": 1, "b": {"c": 2}}
    ttl = await _ttl(provider, provider.get_key("lead"))
    assert DEFAULT_TTL_SECONDS - 5 <= ttl <= DEFAULT_TTL_SECONDS


@pytest.mark.asyncio
async def test_custom_default_ttl(client):
    provider = RedisChatStateProvider(client, "s", default_ttl=120)
    await provider.set_key_value("lead1", "k", "v")
    await provider.set_store("lead2", {"k": "v"})
    assert 115 <= await _ttl(provider, provider.get_key("lead1")) <= 120
    assert 115 <= await _ttl(provider, provider.get_key("lead2")) <= 120


@pytest.mark.asyncio
async def test_explicit_ttl_overrides_default(client):
    provider = RedisChatStateProvider(client, "s")
    await provider.set_key_value("lead1", "k", "v", ttl_in_seconds=60)
    await provider.set_store("lead2", {"k": "v"}, ttl=90)
    assert 55 <= await _ttl(provider, provider.get_key("lead1")) <= 60
    assert 85 <= await _ttl(provider, provider.get_key("lead2")) <= 90


@pytest.mark.asyncio
async def test_default_ttl_none_opts_out(client):
    provider = RedisChatStateProvider(client, "s", default_ttl=None)
    await provider.set_key_value("lead1", "k", "v")
    await provider.set_store("lead2", {"k": "v"})
    assert await _ttl(provider, provider.get_key("lead1")) == -1
    assert await _ttl(provider, provider.get_key("lead2")) == -1


@pytest.mark.asyncio
async def test_explicit_ttl_with_opt_out_default(client):
    provider = RedisChatStateProvider(client, "s", default_ttl=None)
    await provider.set_key_value("lead", "k", "v", ttl_in_seconds=30)
    assert 25 <= await _ttl(provider, provider.get_key("lead")) <= 30


@pytest.mark.asyncio
async def test_set_store_empty_is_noop(client):
    provider = RedisChatStateProvider(client, "s")
    await provider.set_store("lead", {})
    assert await provider.get_store("lead") is None


@pytest.mark.asyncio
async def test_clear_all_stores_uses_scan_and_unlink(client, monkeypatch):
    provider = RedisChatStateProvider(client, "s")
    for i in range(5):
        await provider.set_key_value(f"lead{i}", "k", "v")
    await _set_raw(provider, "other:lead")

    _forbid_keys(provider, monkeypatch)
    scan_calls = _record_calls(provider, monkeypatch, "scan")
    unlink_calls = _record_calls(provider, monkeypatch, "unlink")

    await provider.clear_all_stores()

    assert scan_calls
    unlinked = {key for call in unlink_calls for key in call}
    assert unlinked == {provider.get_key(f"lead{i}").encode() for i in range(5)}
    for i in range(5):
        assert await provider.get_store(f"lead{i}") is None
    assert await provider._run(provider.client.exists, "other:lead") == 1


@pytest.mark.asyncio
async def test_clear_all_stores_unlinks_in_batches(client, monkeypatch):
    monkeypatch.setattr(state_redis_provider, "SCAN_BATCH_SIZE", 10)
    provider = RedisChatStateProvider(client, "s")
    total = 55
    for i in range(total):
        await provider.set_key_value(f"lead{i}", "k", "v")

    _forbid_keys(provider, monkeypatch)
    unlink_calls = _record_calls(provider, monkeypatch, "unlink")

    await provider.clear_all_stores()

    assert len(unlink_calls) > 1
    assert all(len(call) < total for call in unlink_calls)
    assert sum(len(call) for call in unlink_calls) == total
    assert await provider._run(provider.client.dbsize) == 0


@pytest.mark.asyncio
async def test_clear_all_stores_on_empty_db(client, monkeypatch):
    provider = RedisChatStateProvider(client, "s")
    _forbid_keys(provider, monkeypatch)
    unlink_calls = _record_calls(provider, monkeypatch, "unlink")
    await provider.clear_all_stores()
    assert unlink_calls == []


@pytest.mark.asyncio
async def test_clear_all_stores_escapes_glob_in_prefix(client):
    provider = RedisChatStateProvider(client, "s*")
    await provider.set_key_value("lead", "k", "v")
    await _set_raw(provider, "sX:lead")

    await provider.clear_all_stores()

    assert await provider.get_store("lead") is None
    assert await provider._run(provider.client.exists, "sX:lead") == 1
