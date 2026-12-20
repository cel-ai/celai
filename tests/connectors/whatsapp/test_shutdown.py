"""Tests for WhatsApp connector clean shutdown (Issue #136).

Tests verify:
1. shutdown() is async and can be awaited
2. shutdown() awaits dispatcher.stop()
3. shutdown() cancels in-flight tasks so session locks are released immediately
4. shutdown() closes the deduplicator
5. shutdown() closes the pooled aiohttp session
6. MessageGateway handles both sync and async shutdown methods
"""
import asyncio
import inspect
from unittest.mock import AsyncMock, MagicMock

import pytest

from cel.connectors.whatsapp.whatsapp_connector import WhatsappConnector
from cel.connectors.whatsapp.dispatcher import RedisStreamDispatcher
from cel.connectors.whatsapp.deduplication import RedisDeduplicator, NoOpDeduplicator
from cel.gateway.message_gateway import MessageGateway
from cel.gateway.model.base_connector import BaseConnector
from cel.gateway.model.message_gateway_context import MessageGatewayContext


class TestWhatsappConnectorShutdownIsAsync:
    """Tests that WhatsappConnector.shutdown() is properly async."""

    def test_shutdown_is_coroutine_function(self):
        """Verify shutdown() is a coroutine function that can be awaited."""
        connector = WhatsappConnector(token="test", phone_number_id="123")
        assert inspect.iscoroutinefunction(connector.shutdown)

    @pytest.mark.asyncio
    async def test_shutdown_can_be_awaited(self):
        """Verify shutdown() completes when awaited."""
        connector = WhatsappConnector(token="test", phone_number_id="123")
        context = MagicMock(spec=MessageGatewayContext)

        await connector.shutdown(context)


class TestShutdownAwaitsDispatcher:
    """Tests that shutdown() properly awaits dispatcher.stop()."""

    @pytest.mark.asyncio
    async def test_shutdown_awaits_dispatcher_stop(self):
        """Verify shutdown() awaits dispatcher.stop() before returning."""
        mock_redis = AsyncMock()
        dispatcher = RedisStreamDispatcher(redis=mock_redis)
        dispatcher.stop = AsyncMock()

        connector = WhatsappConnector(
            token="test",
            phone_number_id="123",
            dispatcher=dispatcher
        )
        context = MagicMock(spec=MessageGatewayContext)

        await connector.shutdown(context)

        dispatcher.stop.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_shutdown_order_dispatcher_before_session(self):
        """Verify dispatcher stops before session closes."""
        call_order = []

        mock_redis = AsyncMock()
        dispatcher = RedisStreamDispatcher(redis=mock_redis)

        async def track_stop():
            call_order.append("dispatcher_stop")

        dispatcher.stop = track_stop

        connector = WhatsappConnector(
            token="test",
            phone_number_id="123",
            dispatcher=dispatcher
        )

        await connector._get_session()

        original_close = connector._close_session

        async def track_close():
            call_order.append("session_close")
            await original_close()

        connector._close_session = track_close

        context = MagicMock(spec=MessageGatewayContext)
        await connector.shutdown(context)

        assert call_order.index("dispatcher_stop") < call_order.index("session_close"), \
            "Dispatcher should stop before session closes"


class TestShutdownCancelsInflightTasks:
    """Tests that shutdown() cancels in-flight tasks."""

    @pytest.mark.asyncio
    async def test_inflight_tasks_are_cancelled(self):
        """Verify in-flight tasks are cancelled on shutdown."""
        connector = WhatsappConnector(token="test", phone_number_id="123")

        task_started = asyncio.Event()
        task_cancelled = asyncio.Event()

        async def long_running_task():
            task_started.set()
            try:
                await asyncio.sleep(100)
            except asyncio.CancelledError:
                task_cancelled.set()
                raise

        async with connector._inflight_lock:
            task = asyncio.create_task(long_running_task())
            connector._inflight_tasks.add(task)

        await task_started.wait()
        context = MagicMock(spec=MessageGatewayContext)
        await connector.shutdown(context)

        assert task_cancelled.is_set(), "Task should have been cancelled"
        assert task.cancelled() or task.done()

    @pytest.mark.asyncio
    async def test_inflight_tasks_set_is_empty_after_shutdown(self):
        """Verify _inflight_tasks is empty after shutdown."""
        connector = WhatsappConnector(token="test", phone_number_id="123")
        context = MagicMock(spec=MessageGatewayContext)

        task_started = asyncio.Event()
        task_complete = asyncio.Event()

        async def tracked_task():
            task_started.set()
            try:
                await asyncio.sleep(0.5)
            except asyncio.CancelledError:
                pass
            finally:
                task_complete.set()

        async with connector._inflight_lock:
            task = asyncio.create_task(tracked_task())
            connector._inflight_tasks.add(task)

        await task_started.wait()
        await connector.shutdown(context)
        await task_complete.wait()

        async with connector._inflight_lock:
            assert len(connector._inflight_tasks) == 0


class TestShutdownClosesDeduplicator:
    """Tests that shutdown() closes the deduplicator."""

    @pytest.mark.asyncio
    async def test_shutdown_closes_redis_deduplicator(self):
        """Verify shutdown() awaits deduplicator.close()."""
        mock_redis = AsyncMock()
        deduplicator = RedisDeduplicator(redis=mock_redis)
        deduplicator.close = AsyncMock()

        connector = WhatsappConnector(
            token="test",
            phone_number_id="123",
            deduplicator=deduplicator
        )
        context = MagicMock(spec=MessageGatewayContext)

        await connector.shutdown(context)

        deduplicator.close.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_shutdown_handles_noop_deduplicator(self):
        """Verify shutdown() handles NoOpDeduplicator gracefully."""
        connector = WhatsappConnector(
            token="test",
            phone_number_id="123",
            deduplicator=NoOpDeduplicator()
        )
        context = MagicMock(spec=MessageGatewayContext)

        await connector.shutdown(context)


class TestShutdownClosesSession:
    """Tests that shutdown() closes the pooled aiohttp session."""

    @pytest.mark.asyncio
    async def test_shutdown_closes_session(self):
        """Verify shutdown() closes the HTTP session."""
        connector = WhatsappConnector(token="test", phone_number_id="123")
        session = await connector._get_session()
        assert not session.closed

        context = MagicMock(spec=MessageGatewayContext)
        await connector.shutdown(context)

        assert connector._session is None

    @pytest.mark.asyncio
    async def test_shutdown_handles_no_session(self):
        """Verify shutdown() handles case when no session was created."""
        connector = WhatsappConnector(token="test", phone_number_id="123")
        assert connector._session is None

        context = MagicMock(spec=MessageGatewayContext)
        await connector.shutdown(context)

        assert connector._session is None


class TestMessageGatewayAsyncShutdown:
    """Tests that MessageGateway handles async connector shutdown."""

    @pytest.mark.asyncio
    async def test_gateway_awaits_async_shutdown(self):
        """Verify MessageGateway.__shutdown awaits async connector shutdown."""
        shutdown_awaited = asyncio.Event()

        class AsyncConnector(BaseConnector):
            def name(self):
                return "async-test"

            def get_router(self):
                return None

            def startup(self, context):
                pass

            async def shutdown(self, context):
                shutdown_awaited.set()

            def set_gateway(self, gateway):
                self.gateway = gateway

        connector = AsyncConnector()
        gateway = MessageGateway()
        gateway.connectors.append(connector)

        await gateway._MessageGateway__shutdown()

        assert shutdown_awaited.is_set(), "Async shutdown should have been awaited"

    @pytest.mark.asyncio
    async def test_gateway_calls_sync_shutdown(self):
        """Verify MessageGateway.__shutdown calls sync connector shutdown."""
        shutdown_called = False

        class SyncConnector(BaseConnector):
            def name(self):
                return "sync-test"

            def get_router(self):
                return None

            def startup(self, context):
                pass

            def shutdown(self, context):
                nonlocal shutdown_called
                shutdown_called = True

            def set_gateway(self, gateway):
                self.gateway = gateway

        connector = SyncConnector()
        gateway = MessageGateway()
        gateway.connectors.append(connector)

        await gateway._MessageGateway__shutdown()

        assert shutdown_called, "Sync shutdown should have been called"

    @pytest.mark.asyncio
    async def test_gateway_handles_mixed_connectors(self):
        """Verify MessageGateway handles mix of sync and async connectors."""
        shutdown_order = []

        class SyncConnector(BaseConnector):
            def name(self):
                return "sync-test"

            def get_router(self):
                return None

            def startup(self, context):
                pass

            def shutdown(self, context):
                shutdown_order.append("sync")

            def set_gateway(self, gateway):
                self.gateway = gateway

        class AsyncConnector(BaseConnector):
            def name(self):
                return "async-test"

            def get_router(self):
                return None

            def startup(self, context):
                pass

            async def shutdown(self, context):
                shutdown_order.append("async")

            def set_gateway(self, gateway):
                self.gateway = gateway

        gateway = MessageGateway()
        gateway.connectors.append(SyncConnector())
        gateway.connectors.append(AsyncConnector())

        await gateway._MessageGateway__shutdown()

        assert "sync" in shutdown_order
        assert "async" in shutdown_order
        assert len(shutdown_order) == 2

    @pytest.mark.asyncio
    async def test_gateway_shutdown_is_async(self):
        """Verify MessageGateway.__shutdown is a coroutine function."""
        gateway = MessageGateway()
        assert inspect.iscoroutinefunction(gateway._MessageGateway__shutdown)


class TestShutdownFullLifecycle:
    """Integration tests for full shutdown lifecycle."""

    @pytest.mark.asyncio
    async def test_full_shutdown_lifecycle(self):
        """Verify complete shutdown sequence."""
        mock_redis = AsyncMock()
        dispatcher = RedisStreamDispatcher(redis=mock_redis)
        dispatcher.stop = AsyncMock()

        deduplicator = RedisDeduplicator(redis=mock_redis)
        deduplicator.close = AsyncMock()

        connector = WhatsappConnector(
            token="test",
            phone_number_id="123",
            dispatcher=dispatcher,
            deduplicator=deduplicator
        )

        session = await connector._get_session()
        assert not session.closed

        context = MagicMock(spec=MessageGatewayContext)
        await connector.shutdown(context)

        dispatcher.stop.assert_awaited_once()
        deduplicator.close.assert_awaited_once()
        assert connector._session is None

    @pytest.mark.asyncio
    async def test_shutdown_idempotent(self):
        """Verify shutdown can be called multiple times safely."""
        connector = WhatsappConnector(token="test", phone_number_id="123")
        context = MagicMock(spec=MessageGatewayContext)

        await connector._get_session()

        await connector.shutdown(context)
        await connector.shutdown(context)
        await connector.shutdown(context)

        assert connector._session is None
