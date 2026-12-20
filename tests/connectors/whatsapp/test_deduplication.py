"""Tests for WhatsApp webhook message deduplication (SCL-02)."""
import asyncio

import fakeredis.aioredis
import pytest
import pytest_asyncio

from cel.connectors.whatsapp.deduplication import (
    InMemoryDeduplicator,
    MessageDeduplicator,
    NoOpDeduplicator,
    RedisDeduplicator,
    extract_wamid,
)


class TestExtractWamid:
    """Tests for wamid extraction from webhook payloads."""

    def test_extract_wamid_from_valid_payload(self):
        data = {
            "entry": [{
                "changes": [{
                    "value": {
                        "messages": [{"id": "wamid.123abc"}]
                    }
                }]
            }]
        }
        assert extract_wamid(data) == "wamid.123abc"

    def test_extract_wamid_no_messages(self):
        data = {
            "entry": [{
                "changes": [{
                    "value": {"statuses": []}
                }]
            }]
        }
        assert extract_wamid(data) is None

    def test_extract_wamid_empty_messages(self):
        data = {
            "entry": [{
                "changes": [{
                    "value": {"messages": []}
                }]
            }]
        }
        assert extract_wamid(data) is None

    def test_extract_wamid_malformed_payload(self):
        assert extract_wamid({}) is None
        assert extract_wamid({"entry": []}) is None
        assert extract_wamid({"entry": [{}]}) is None


class TestNoOpDeduplicator:
    """Tests for NoOpDeduplicator."""

    @pytest.mark.asyncio
    async def test_never_reports_duplicate(self):
        dedup = NoOpDeduplicator()
        assert await dedup.is_duplicate("wamid.1") is False
        assert await dedup.is_duplicate("wamid.1") is False
        assert await dedup.is_duplicate("wamid.1") is False

    @pytest.mark.asyncio
    async def test_close_is_noop(self):
        dedup = NoOpDeduplicator()
        await dedup.close()


class TestInMemoryDeduplicator:
    """Tests for InMemoryDeduplicator."""

    @pytest.mark.asyncio
    async def test_first_occurrence_is_not_duplicate(self):
        dedup = InMemoryDeduplicator()
        assert await dedup.is_duplicate("wamid.1") is False

    @pytest.mark.asyncio
    async def test_second_occurrence_is_duplicate(self):
        dedup = InMemoryDeduplicator()
        assert await dedup.is_duplicate("wamid.1") is False
        assert await dedup.is_duplicate("wamid.1") is True

    @pytest.mark.asyncio
    async def test_different_wamids_are_independent(self):
        dedup = InMemoryDeduplicator()
        assert await dedup.is_duplicate("wamid.1") is False
        assert await dedup.is_duplicate("wamid.2") is False
        assert await dedup.is_duplicate("wamid.1") is True
        assert await dedup.is_duplicate("wamid.2") is True

    @pytest.mark.asyncio
    async def test_namespace_isolation(self):
        dedup_a = InMemoryDeduplicator(namespace="partner_a")
        dedup_b = InMemoryDeduplicator(namespace="partner_b")

        assert await dedup_a.is_duplicate("wamid.1") is False
        assert await dedup_b.is_duplicate("wamid.1") is False

        assert await dedup_a.is_duplicate("wamid.1") is True
        assert await dedup_b.is_duplicate("wamid.1") is True

    @pytest.mark.asyncio
    async def test_lru_eviction(self):
        dedup = InMemoryDeduplicator(max_entries=3)

        for i in range(1, 5):
            await dedup.is_duplicate(f"wamid.{i}")

        assert await dedup.is_duplicate("wamid.1") is False
        assert await dedup.is_duplicate("wamid.4") is True

    @pytest.mark.asyncio
    async def test_ttl_expiration(self):
        dedup = InMemoryDeduplicator(ttl_seconds=0)

        assert await dedup.is_duplicate("wamid.1") is False
        await asyncio.sleep(0.01)
        assert await dedup.is_duplicate("wamid.1") is False

    @pytest.mark.asyncio
    async def test_concurrent_access(self):
        dedup = InMemoryDeduplicator()

        async def check(wamid: str):
            return await dedup.is_duplicate(wamid)

        results = await asyncio.gather(*[check("wamid.1") for _ in range(10)])
        assert results.count(False) == 1
        assert results.count(True) == 9


@pytest_asyncio.fixture
async def redis_client():
    return fakeredis.aioredis.FakeRedis()


class TestRedisDeduplicator:
    """Tests for RedisDeduplicator."""

    @pytest.mark.asyncio
    async def test_first_occurrence_is_not_duplicate(self, redis_client):
        dedup = RedisDeduplicator(redis=redis_client)
        assert await dedup.is_duplicate("wamid.1") is False

    @pytest.mark.asyncio
    async def test_second_occurrence_is_duplicate(self, redis_client):
        dedup = RedisDeduplicator(redis=redis_client)
        assert await dedup.is_duplicate("wamid.1") is False
        assert await dedup.is_duplicate("wamid.1") is True

    @pytest.mark.asyncio
    async def test_different_wamids_are_independent(self, redis_client):
        dedup = RedisDeduplicator(redis=redis_client)
        assert await dedup.is_duplicate("wamid.1") is False
        assert await dedup.is_duplicate("wamid.2") is False
        assert await dedup.is_duplicate("wamid.1") is True
        assert await dedup.is_duplicate("wamid.2") is True

    @pytest.mark.asyncio
    async def test_namespace_isolation(self, redis_client):
        dedup_a = RedisDeduplicator(redis=redis_client, namespace="partner_a")
        dedup_b = RedisDeduplicator(redis=redis_client, namespace="partner_b")

        assert await dedup_a.is_duplicate("wamid.1") is False
        assert await dedup_b.is_duplicate("wamid.1") is False

        assert await dedup_a.is_duplicate("wamid.1") is True
        assert await dedup_b.is_duplicate("wamid.1") is True

    @pytest.mark.asyncio
    async def test_key_prefix_isolation(self, redis_client):
        dedup_a = RedisDeduplicator(redis=redis_client, key_prefix="app1:dedup")
        dedup_b = RedisDeduplicator(redis=redis_client, key_prefix="app2:dedup")

        assert await dedup_a.is_duplicate("wamid.1") is False
        assert await dedup_b.is_duplicate("wamid.1") is False

    @pytest.mark.asyncio
    async def test_set_nx_ex_atomicity(self, redis_client):
        dedup = RedisDeduplicator(redis=redis_client, ttl_seconds=3600)

        assert await dedup.is_duplicate("wamid.1") is False

        key = dedup._make_key("wamid.1")
        ttl = await redis_client.ttl(key)
        assert ttl > 0 and ttl <= 3600

    @pytest.mark.asyncio
    async def test_ttl_is_configurable(self, redis_client):
        dedup = RedisDeduplicator(redis=redis_client, ttl_seconds=120)

        assert await dedup.is_duplicate("wamid.1") is False

        key = dedup._make_key("wamid.1")
        ttl = await redis_client.ttl(key)
        assert ttl <= 120

    @pytest.mark.asyncio
    async def test_concurrent_requests(self, redis_client):
        dedup = RedisDeduplicator(redis=redis_client)

        async def check(wamid: str):
            return await dedup.is_duplicate(wamid)

        results = await asyncio.gather(*[check("wamid.1") for _ in range(10)])
        assert results.count(False) == 1
        assert results.count(True) == 9

    @pytest.mark.asyncio
    async def test_shared_redis_across_instances(self):
        server = fakeredis.FakeServer()
        client_a = fakeredis.aioredis.FakeRedis(server=server)
        client_b = fakeredis.aioredis.FakeRedis(server=server)

        dedup_a = RedisDeduplicator(redis=client_a)
        dedup_b = RedisDeduplicator(redis=client_b)

        assert await dedup_a.is_duplicate("wamid.1") is False
        assert await dedup_b.is_duplicate("wamid.1") is True


class TestDeduplicatorInterface:
    """Tests to verify interface compliance."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("dedup_class", [
        NoOpDeduplicator,
        InMemoryDeduplicator,
    ])
    async def test_implements_interface(self, dedup_class):
        dedup = dedup_class()
        assert isinstance(dedup, MessageDeduplicator)
        assert hasattr(dedup, 'is_duplicate')
        assert hasattr(dedup, 'close')

    @pytest.mark.asyncio
    async def test_redis_implements_interface(self, redis_client):
        dedup = RedisDeduplicator(redis=redis_client)
        assert isinstance(dedup, MessageDeduplicator)
        assert hasattr(dedup, 'is_duplicate')
        assert hasattr(dedup, 'close')
