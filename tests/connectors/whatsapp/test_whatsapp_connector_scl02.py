"""Tests for WhatsappConnector SCL-02 integration (dedup + dispatcher)."""
import json
from unittest.mock import AsyncMock, MagicMock, patch

import fakeredis.aioredis
import pytest
import pytest_asyncio
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cel.connectors.whatsapp import WhatsappConnector
from cel.connectors.whatsapp.deduplication import (
    InMemoryDeduplicator,
    NoOpDeduplicator,
    RedisDeduplicator,
)
from cel.connectors.whatsapp.dispatcher import RedisStreamDispatcher


def make_webhook_payload(wamid: str = "wamid.test123") -> dict:
    """Create a valid WhatsApp webhook payload."""
    return {
        "object": "whatsapp_business_account",
        "entry": [{
            "changes": [{
                "field": "messages",
                "value": {
                    "metadata": {"display_phone_number": "15550001111"},
                    "messages": [{
                        "id": wamid,
                        "from": "15550002222",
                        "type": "text",
                        "text": {"body": "Hello"},
                    }]
                }
            }]
        }]
    }


def make_connector(**kwargs) -> WhatsappConnector:
    """Create a WhatsappConnector with defaults."""
    defaults = {
        "token": "test-token",
        "phone_number_id": "123456789",
    }
    defaults.update(kwargs)
    return WhatsappConnector(**defaults)


def webhook_client(connector: WhatsappConnector):
    """Create a test client for the connector's webhook."""
    processed = []

    async def record(data):
        processed.append(data)

    connector._WhatsappConnector__process_message = record
    app = FastAPI()
    app.include_router(connector.get_router())
    return TestClient(app), processed


class TestConnectorBackwardCompatibility:
    """Verify SCL-02 doesn't break existing behavior."""

    def test_default_deduplicator_is_noop(self):
        connector = make_connector()
        assert isinstance(connector.deduplicator, NoOpDeduplicator)

    def test_default_dispatcher_is_none(self):
        connector = make_connector()
        assert connector.dispatcher is None

    def test_webhook_works_without_deduplicator_or_dispatcher(self):
        connector = make_connector()
        client, processed = webhook_client(connector)

        response = client.post(
            "/whatsapp/",
            content=json.dumps(make_webhook_payload()).encode()
        )

        assert response.status_code == 200
        assert response.json() == {"success": True}
        assert len(processed) == 1

    def test_duplicate_webhooks_processed_without_deduplicator(self):
        connector = make_connector()
        client, processed = webhook_client(connector)
        payload = json.dumps(make_webhook_payload("wamid.same")).encode()

        for _ in range(3):
            client.post("/whatsapp/", content=payload)

        assert len(processed) == 3


class TestConnectorWithInMemoryDeduplicator:
    """Tests for WhatsappConnector with InMemoryDeduplicator."""

    def test_first_message_is_processed(self):
        dedup = InMemoryDeduplicator()
        connector = make_connector(deduplicator=dedup)
        client, processed = webhook_client(connector)

        response = client.post(
            "/whatsapp/",
            content=json.dumps(make_webhook_payload("wamid.1")).encode()
        )

        assert response.status_code == 200
        assert len(processed) == 1

    def test_duplicate_message_is_dropped(self):
        dedup = InMemoryDeduplicator()
        connector = make_connector(deduplicator=dedup)
        client, processed = webhook_client(connector)
        payload = json.dumps(make_webhook_payload("wamid.dup")).encode()

        client.post("/whatsapp/", content=payload)
        client.post("/whatsapp/", content=payload)
        client.post("/whatsapp/", content=payload)

        assert len(processed) == 1

    def test_different_wamids_are_all_processed(self):
        dedup = InMemoryDeduplicator()
        connector = make_connector(deduplicator=dedup)
        client, processed = webhook_client(connector)

        for i in range(5):
            payload = json.dumps(make_webhook_payload(f"wamid.{i}")).encode()
            client.post("/whatsapp/", content=payload)

        assert len(processed) == 5

    def test_duplicate_returns_200_ok(self):
        dedup = InMemoryDeduplicator()
        connector = make_connector(deduplicator=dedup)
        client, _ = webhook_client(connector)
        payload = json.dumps(make_webhook_payload("wamid.dup")).encode()

        client.post("/whatsapp/", content=payload)
        response = client.post("/whatsapp/", content=payload)

        assert response.status_code == 200
        assert response.json() == {"success": True}


@pytest_asyncio.fixture
async def redis_client():
    return fakeredis.aioredis.FakeRedis()


class TestConnectorWithRedisDeduplicator:
    """Tests for WhatsappConnector with RedisDeduplicator."""

    def test_first_message_is_processed(self, redis_client):
        dedup = RedisDeduplicator(redis=redis_client)
        connector = make_connector(deduplicator=dedup)
        client, processed = webhook_client(connector)

        response = client.post(
            "/whatsapp/",
            content=json.dumps(make_webhook_payload("wamid.1")).encode()
        )

        assert response.status_code == 200
        assert len(processed) == 1

    def test_duplicate_message_is_dropped(self, redis_client):
        dedup = RedisDeduplicator(redis=redis_client)
        connector = make_connector(deduplicator=dedup)
        client, processed = webhook_client(connector)
        payload = json.dumps(make_webhook_payload("wamid.dup")).encode()

        client.post("/whatsapp/", content=payload)
        client.post("/whatsapp/", content=payload)
        client.post("/whatsapp/", content=payload)

        assert len(processed) == 1

    def test_namespace_isolation_across_connectors(self, redis_client):
        dedup_a = RedisDeduplicator(redis=redis_client, namespace="partner_a")
        dedup_b = RedisDeduplicator(redis=redis_client, namespace="partner_b")

        conn_a = make_connector(deduplicator=dedup_a, phone_number_id="111")
        conn_b = make_connector(deduplicator=dedup_b, phone_number_id="222")

        client_a, processed_a = webhook_client(conn_a)
        client_b, processed_b = webhook_client(conn_b)

        payload = json.dumps(make_webhook_payload("wamid.shared")).encode()

        client_a.post("/whatsapp/", content=payload)
        client_b.post("/whatsapp/", content=payload)

        assert len(processed_a) == 1
        assert len(processed_b) == 1


class TestConnectorWithCustomDispatcher:
    """Tests for WhatsappConnector with custom TaskDispatcher."""

    def test_dispatcher_receives_task(self):
        dispatcher = MagicMock()
        dispatcher.dispatch = AsyncMock()

        connector = make_connector(dispatcher=dispatcher)
        client, _ = webhook_client(connector)

        payload = make_webhook_payload("wamid.1")
        client.post("/whatsapp/", content=json.dumps(payload).encode())

        dispatcher.dispatch.assert_called_once()
        call_args = dispatcher.dispatch.call_args
        assert call_args[0][1] == payload

    def test_dispatcher_not_used_when_none(self):
        connector = make_connector(dispatcher=None)
        client, processed = webhook_client(connector)

        client.post(
            "/whatsapp/",
            content=json.dumps(make_webhook_payload()).encode()
        )

        assert len(processed) == 1


class TestConnectorWithRedisStreamDispatcher:
    """Tests for WhatsappConnector with RedisStreamDispatcher."""

    @pytest.mark.asyncio
    async def test_message_dispatched_to_stream(self, redis_client):
        dispatcher = RedisStreamDispatcher(redis=redis_client)
        connector = make_connector(dispatcher=dispatcher)
        client, _ = webhook_client(connector)

        client.post(
            "/whatsapp/",
            content=json.dumps(make_webhook_payload()).encode()
        )

        length = await redis_client.xlen(dispatcher.stream_key)
        assert length == 1


class TestConnectorDeduplicationAndDispatcherCombined:
    """Tests for combined deduplication and dispatcher."""

    def test_dedup_before_dispatch(self, redis_client):
        dedup = InMemoryDeduplicator()
        dispatcher = MagicMock()
        dispatcher.dispatch = AsyncMock()

        connector = make_connector(deduplicator=dedup, dispatcher=dispatcher)
        client, _ = webhook_client(connector)
        payload = json.dumps(make_webhook_payload("wamid.combo")).encode()

        client.post("/whatsapp/", content=payload)
        client.post("/whatsapp/", content=payload)
        client.post("/whatsapp/", content=payload)

        assert dispatcher.dispatch.call_count == 1

    def test_no_wamid_still_dispatches(self):
        dedup = InMemoryDeduplicator()
        connector = make_connector(deduplicator=dedup)
        client, processed = webhook_client(connector)

        payload = {
            "object": "whatsapp_business_account",
            "entry": [{
                "changes": [{
                    "field": "messages",
                    "value": {
                        "metadata": {"display_phone_number": "15550001111"},
                        "statuses": [{"id": "status123"}]
                    }
                }]
            }]
        }

        client.post("/whatsapp/", content=json.dumps(payload).encode())
        client.post("/whatsapp/", content=json.dumps(payload).encode())

        assert len(processed) == 2


class TestConnectorLifecycle:
    """Tests for connector startup/shutdown with dispatcher."""

    @pytest.mark.asyncio
    async def test_startup_starts_dispatcher(self, redis_client):
        dispatcher = RedisStreamDispatcher(redis=redis_client)
        connector = make_connector(dispatcher=dispatcher)

        with patch.object(dispatcher, 'start', new_callable=AsyncMock) as mock_start:
            await connector._start_dispatcher()
            mock_start.assert_called_once()

    @pytest.mark.asyncio
    async def test_shutdown_stops_dispatcher(self, redis_client):
        dispatcher = RedisStreamDispatcher(redis=redis_client)
        connector = make_connector(dispatcher=dispatcher)

        with patch.object(dispatcher, 'stop', new_callable=AsyncMock) as mock_stop:
            await connector._stop_dispatcher()
            mock_stop.assert_called_once()

    @pytest.mark.asyncio
    async def test_shutdown_closes_deduplicator(self, redis_client):
        dedup = RedisDeduplicator(redis=redis_client)
        connector = make_connector(deduplicator=dedup)

        with patch.object(dedup, 'close', new_callable=AsyncMock) as mock_close:
            await connector._close_deduplicator()
            mock_close.assert_called_once()

    @pytest.mark.asyncio
    async def test_lifecycle_with_redis_stream_dispatcher(self, redis_client):
        processed = []

        async def handler(data):
            processed.append(data)

        dispatcher = RedisStreamDispatcher(redis=redis_client)
        dispatcher.set_handler(handler)
        connector = make_connector(dispatcher=dispatcher)

        client, _ = webhook_client(connector)
        client.post(
            "/whatsapp/",
            content=json.dumps(make_webhook_payload()).encode()
        )

        await dispatcher._ensure_consumer_group()
        result = await redis_client.xreadgroup(
            dispatcher.consumer_group,
            dispatcher.consumer_name,
            {dispatcher.stream_key: ">"},
            count=10,
            block=100,
        )
        for stream_name, messages in result:
            for msg_id, fields in messages:
                await dispatcher._process_message(msg_id, fields)

        assert len(processed) == 1
