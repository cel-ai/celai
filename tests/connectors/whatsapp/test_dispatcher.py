"""Tests for WhatsApp webhook task dispatcher (SCL-02)."""
import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import fakeredis.aioredis
import pytest
import pytest_asyncio

from cel.connectors.whatsapp.dispatcher import (
    BackgroundTasksDispatcher,
    RedisStreamDispatcher,
    TaskDispatcher,
)


class TestBackgroundTasksDispatcher:
    """Tests for BackgroundTasksDispatcher (default, backward compatible)."""

    @pytest.mark.asyncio
    async def test_dispatch_adds_task(self):
        background_tasks = MagicMock()
        handler = AsyncMock()
        data = {"message": "test"}

        dispatcher = BackgroundTasksDispatcher(background_tasks)
        await dispatcher.dispatch(handler, data)

        background_tasks.add_task.assert_called_once_with(handler, data)

    @pytest.mark.asyncio
    async def test_dispatch_with_metadata(self):
        background_tasks = MagicMock()
        handler = AsyncMock()
        data = {"message": "test"}
        metadata = {"source": "webhook"}

        dispatcher = BackgroundTasksDispatcher(background_tasks)
        await dispatcher.dispatch(handler, data, metadata)

        background_tasks.add_task.assert_called_once_with(handler, data)

    @pytest.mark.asyncio
    async def test_start_is_noop(self):
        background_tasks = MagicMock()
        dispatcher = BackgroundTasksDispatcher(background_tasks)
        await dispatcher.start()

    @pytest.mark.asyncio
    async def test_stop_is_noop(self):
        background_tasks = MagicMock()
        dispatcher = BackgroundTasksDispatcher(background_tasks)
        await dispatcher.stop()

    def test_implements_interface(self):
        background_tasks = MagicMock()
        dispatcher = BackgroundTasksDispatcher(background_tasks)
        assert isinstance(dispatcher, TaskDispatcher)


@pytest_asyncio.fixture
async def redis_client():
    return fakeredis.aioredis.FakeRedis()


class TestRedisStreamDispatcher:
    """Tests for RedisStreamDispatcher."""

    @pytest.mark.asyncio
    async def test_dispatch_adds_to_stream(self, redis_client):
        dispatcher = RedisStreamDispatcher(redis=redis_client)
        handler = AsyncMock()
        data = {"message": "test"}

        await dispatcher.dispatch(handler, data)

        length = await redis_client.xlen(dispatcher.stream_key)
        assert length == 1

    @pytest.mark.asyncio
    async def test_dispatch_stores_data_as_json(self, redis_client):
        dispatcher = RedisStreamDispatcher(redis=redis_client)
        handler = AsyncMock()
        data = {"message": "test", "nested": {"key": "value"}}

        await dispatcher.dispatch(handler, data)

        messages = await redis_client.xrange(dispatcher.stream_key)
        assert len(messages) == 1

        msg_id, fields = messages[0]
        stored_data = json.loads(fields[b"data"])
        assert stored_data == data

    @pytest.mark.asyncio
    async def test_dispatch_includes_task_id(self, redis_client):
        dispatcher = RedisStreamDispatcher(redis=redis_client)
        handler = AsyncMock()

        await dispatcher.dispatch(handler, {"test": 1})

        messages = await redis_client.xrange(dispatcher.stream_key)
        _, fields = messages[0]
        assert b"task_id" in fields
        assert len(fields[b"task_id"]) == 32

    @pytest.mark.asyncio
    async def test_dispatch_with_metadata(self, redis_client):
        dispatcher = RedisStreamDispatcher(redis=redis_client)
        handler = AsyncMock()
        metadata = {"source": "webhook", "partner_id": "p1"}

        await dispatcher.dispatch(handler, {"test": 1}, metadata)

        messages = await redis_client.xrange(dispatcher.stream_key)
        _, fields = messages[0]
        stored_metadata = json.loads(fields[b"metadata"])
        assert stored_metadata == metadata

    @pytest.mark.asyncio
    async def test_custom_stream_key(self, redis_client):
        dispatcher = RedisStreamDispatcher(
            redis=redis_client,
            stream_key="custom:stream:key"
        )
        await dispatcher.dispatch(AsyncMock(), {"test": 1})

        length = await redis_client.xlen("custom:stream:key")
        assert length == 1

    @pytest.mark.asyncio
    async def test_start_creates_consumer_group(self, redis_client):
        dispatcher = RedisStreamDispatcher(redis=redis_client)
        await dispatcher._ensure_consumer_group()

        groups = await redis_client.xinfo_groups(dispatcher.stream_key)
        assert len(groups) == 1
        name = groups[0].get(b"name") or groups[0].get("name")
        expected = dispatcher.consumer_group.encode() if isinstance(name, bytes) else dispatcher.consumer_group
        assert name == expected

    @pytest.mark.asyncio
    async def test_consumer_processes_message(self, redis_client):
        processed = []

        async def handler(data):
            processed.append(data)

        dispatcher = RedisStreamDispatcher(redis=redis_client)
        dispatcher.set_handler(handler)

        await dispatcher.dispatch(AsyncMock(), {"test": "value"})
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
        assert processed[0] == {"test": "value"}

    @pytest.mark.asyncio
    async def test_consumer_acks_after_processing(self, redis_client):
        async def handler(data):
            pass

        dispatcher = RedisStreamDispatcher(redis=redis_client)
        dispatcher.set_handler(handler)

        await dispatcher.dispatch(AsyncMock(), {"test": 1})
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

        pending = await redis_client.xpending(
            dispatcher.stream_key,
            dispatcher.consumer_group
        )
        pending_count = pending.get(b"pending") or pending.get("pending", 0)
        assert pending_count == 0

    @pytest.mark.asyncio
    async def test_multiple_messages_processed_in_order(self, redis_client):
        processed = []

        async def handler(data):
            processed.append(data["seq"])

        dispatcher = RedisStreamDispatcher(redis=redis_client)
        dispatcher.set_handler(handler)

        for i in range(5):
            await dispatcher.dispatch(AsyncMock(), {"seq": i})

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

        assert processed == [0, 1, 2, 3, 4]

    @pytest.mark.asyncio
    async def test_stop_sets_running_flag(self, redis_client):
        dispatcher = RedisStreamDispatcher(redis=redis_client)
        dispatcher._running = True
        dispatcher._consumer_task = asyncio.create_task(asyncio.sleep(10))

        await dispatcher.stop()
        assert dispatcher._running is False
        assert dispatcher._consumer_task is None

    @pytest.mark.asyncio
    async def test_stop_is_idempotent(self, redis_client):
        dispatcher = RedisStreamDispatcher(redis=redis_client)
        await dispatcher.stop()
        await dispatcher.stop()

    @pytest.mark.asyncio
    async def test_start_is_idempotent_when_running(self, redis_client):
        dispatcher = RedisStreamDispatcher(redis=redis_client)
        dispatcher._running = True
        fake_task = asyncio.create_task(asyncio.sleep(0.001))
        dispatcher._consumer_task = fake_task

        await dispatcher.start()
        assert dispatcher._consumer_task is fake_task

        dispatcher._running = False
        await fake_task

    @pytest.mark.asyncio
    async def test_handler_error_does_not_crash_process_message(self, redis_client):
        call_count = 0

        async def failing_handler(data):
            nonlocal call_count
            call_count += 1
            raise ValueError("Simulated error")

        dispatcher = RedisStreamDispatcher(redis=redis_client)
        dispatcher.set_handler(failing_handler)

        await dispatcher.dispatch(AsyncMock(), {"test": 1})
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

        assert call_count == 1

    @pytest.mark.asyncio
    async def test_maxlen_limits_stream_size(self, redis_client):
        dispatcher = RedisStreamDispatcher(
            redis=redis_client,
            maxlen=5,
        )

        for i in range(10):
            await dispatcher.dispatch(AsyncMock(), {"seq": i})

        length = await redis_client.xlen(dispatcher.stream_key)
        assert length <= 6

    @pytest.mark.asyncio
    async def test_custom_consumer_name(self, redis_client):
        dispatcher = RedisStreamDispatcher(
            redis=redis_client,
            consumer_name="my-worker-1",
        )
        assert dispatcher.consumer_name == "my-worker-1"

    @pytest.mark.asyncio
    async def test_default_consumer_name_is_unique(self, redis_client):
        d1 = RedisStreamDispatcher(redis=redis_client)
        d2 = RedisStreamDispatcher(redis=redis_client)
        assert d1.consumer_name != d2.consumer_name

    def test_implements_interface(self, redis_client):
        dispatcher = RedisStreamDispatcher(redis=redis_client)
        assert isinstance(dispatcher, TaskDispatcher)


class TestRedisStreamDispatcherRecovery:
    """Tests for Redis Streams consumer recovery (XAUTOCLAIM)."""

    @pytest.mark.asyncio
    async def test_unacked_message_stays_pending(self):
        redis_client = fakeredis.aioredis.FakeRedis()

        dispatcher = RedisStreamDispatcher(redis=redis_client)
        await dispatcher.dispatch(AsyncMock(), {"recover": "me"})
        await dispatcher._ensure_consumer_group()

        result = await redis_client.xreadgroup(
            dispatcher.consumer_group,
            dispatcher.consumer_name,
            {dispatcher.stream_key: ">"},
            count=10,
            block=100,
        )
        assert len(result) == 1

        pending = await redis_client.xpending(
            dispatcher.stream_key,
            dispatcher.consumer_group
        )
        pending_count = pending.get(b"pending") or pending.get("pending", 0)
        assert pending_count == 1

    @pytest.mark.asyncio
    async def test_xautoclaim_signature_works(self):
        redis_client = fakeredis.aioredis.FakeRedis()
        dispatcher = RedisStreamDispatcher(
            redis=redis_client,
            claim_min_idle_ms=0,
        )

        await dispatcher.dispatch(AsyncMock(), {"test": 1})
        await dispatcher._ensure_consumer_group()

        await redis_client.xreadgroup(
            dispatcher.consumer_group,
            "other-consumer",
            {dispatcher.stream_key: ">"},
            count=10,
            block=100,
        )

        result = await redis_client.xautoclaim(
            dispatcher.stream_key,
            dispatcher.consumer_group,
            dispatcher.consumer_name,
            min_idle_time=0,
            start_id="0-0",
            count=10,
        )
        assert result is not None
