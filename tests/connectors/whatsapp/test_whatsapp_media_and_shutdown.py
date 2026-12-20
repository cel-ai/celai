"""Tests for WhatsApp media lookup, error handling, and shutdown (issues #136-#138)."""
import asyncio
import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch
import aiohttp
import pytest

from cel.connectors.whatsapp import (
    WhatsappConnector,
    WhatsAppMediaError,
    query_media_url,
    download_media,
)
from cel.connectors.whatsapp.model.whatsapp_attachment import WhatsappAttachment
from cel.connectors.whatsapp.deduplication import InMemoryDeduplicator
from cel.connectors.whatsapp.dispatcher import RedisStreamDispatcher
from cel.gateway.message_gateway import MessageGateway
from cel.gateway.model.message_gateway_context import MessageGatewayContext
from cel.testing import (
    FakeGraphAPI,
    ROUTE_MEDIA_INFO,
)


ACCESS_TOKEN = "test-access-token"
APP_SECRET = "test-app-secret"


def make_connector(**kwargs) -> WhatsappConnector:
    """Create a WhatsappConnector with defaults."""
    defaults = {
        "token": ACCESS_TOKEN,
        "phone_number_id": "123456789",
    }
    defaults.update(kwargs)
    return WhatsappConnector(**defaults)


def make_image_webhook_payload(
    wamid: str = "wamid.test123",
    media_id: str = "media123",
) -> dict:
    """Create a valid WhatsApp image webhook payload."""
    return {
        "object": "whatsapp_business_account",
        "entry": [{
            "changes": [{
                "field": "messages",
                "value": {
                    "metadata": {"display_phone_number": "15550001111"},
                    "contacts": [{"profile": {"name": "Test User"}, "wa_id": "15550002222"}],
                    "messages": [{
                        "id": wamid,
                        "from": "15550002222",
                        "timestamp": "1700000000",
                        "type": "image",
                        "image": {
                            "id": media_id,
                            "mime_type": "image/jpeg",
                            "sha256": "abc123",
                            "caption": "Test image",
                        },
                    }]
                }
            }]
        }]
    }


class TestWhatsAppMediaError:
    """Tests for the WhatsAppMediaError exception class."""

    def test_error_with_all_fields(self):
        error = WhatsAppMediaError(
            "Test error",
            media_id="media123",
            status_code=500,
            reason="server_error",
            wamid="wamid.test",
        )
        assert str(error) == "Test error media_id=media123 status=500 reason=server_error wamid=wamid.test"
        assert error.to_dict() == {
            "error": "Test error",
            "media_id": "media123",
            "status_code": 500,
            "reason": "server_error",
            "wamid": "wamid.test",
        }

    def test_error_with_minimal_fields(self):
        error = WhatsAppMediaError("Simple error")
        assert str(error) == "Simple error"
        assert error.to_dict()["error"] == "Simple error"


class TestQueryMediaUrlErrorHandling:
    """Tests for query_media_url error handling (issue #137)."""

    @pytest.mark.asyncio
    async def test_raises_on_404(self):
        """404 from Graph API raises WhatsAppMediaError, not KeyError."""
        with FakeGraphAPI() as graph:
            with pytest.raises(WhatsAppMediaError) as exc_info:
                await query_media_url("nonexistent", ACCESS_TOKEN, base_url=graph.base_url)
            assert exc_info.value.status_code == 404
            assert exc_info.value.media_id == "nonexistent"
            assert exc_info.value.reason == "http_404"

    @pytest.mark.asyncio
    async def test_raises_on_500(self):
        """500 from Graph API raises WhatsAppMediaError."""
        with FakeGraphAPI() as graph:
            graph.inject_fault(ROUTE_MEDIA_INFO, 500)
            with pytest.raises(WhatsAppMediaError) as exc_info:
                await query_media_url("media123", ACCESS_TOKEN, base_url=graph.base_url)
            assert exc_info.value.status_code == 500
            assert exc_info.value.reason == "http_500"

    @pytest.mark.asyncio
    async def test_raises_on_timeout(self):
        """Timeout raises WhatsAppMediaError with reason='timeout'."""
        with FakeGraphAPI() as graph:
            fixture = graph.add_media(b"content", "image/jpeg")
            graph.inject_latency(5.0, ROUTE_MEDIA_INFO)
            short_timeout = aiohttp.ClientTimeout(total=0.1)
            with pytest.raises(WhatsAppMediaError) as exc_info:
                await query_media_url(
                    fixture.media_id, ACCESS_TOKEN,
                    base_url=graph.base_url,
                    timeout=short_timeout,
                )
            assert exc_info.value.reason == "timeout"
            assert exc_info.value.media_id == fixture.media_id

    @pytest.mark.asyncio
    async def test_raises_on_missing_url_field(self):
        """HTTP 200 with missing 'url' field raises WhatsAppMediaError."""
        @asynccontextmanager
        async def mock_get(*args, **kwargs):
            mock_resp = MagicMock()
            mock_resp.status = 200

            async def mock_json():
                return {"id": "media123", "mime_type": "image/jpeg"}
            mock_resp.json = mock_json
            yield mock_resp

        async with aiohttp.ClientSession() as session:
            with patch.object(session, 'get', mock_get):
                with pytest.raises(WhatsAppMediaError) as exc_info:
                    await query_media_url(
                        "media123", ACCESS_TOKEN,
                        session=session,
                    )
                assert exc_info.value.reason == "missing_url_field"

    @pytest.mark.asyncio
    async def test_raises_on_invalid_json(self):
        """HTTP 200 with invalid JSON body raises WhatsAppMediaError."""
        @asynccontextmanager
        async def mock_get(*args, **kwargs):
            mock_resp = MagicMock()
            mock_resp.status = 200

            async def mock_json():
                raise json.JSONDecodeError("test", "", 0)
            mock_resp.json = mock_json
            yield mock_resp

        async with aiohttp.ClientSession() as session:
            with patch.object(session, 'get', mock_get):
                with pytest.raises(WhatsAppMediaError) as exc_info:
                    await query_media_url(
                        "media123", ACCESS_TOKEN,
                        session=session,
                    )
                assert exc_info.value.reason == "json_decode_error"

    @pytest.mark.asyncio
    async def test_includes_wamid_in_error(self):
        """wamid is included in the error when provided."""
        with FakeGraphAPI() as graph:
            with pytest.raises(WhatsAppMediaError) as exc_info:
                await query_media_url(
                    "nonexistent", ACCESS_TOKEN,
                    base_url=graph.base_url,
                    wamid="wamid.test123",
                )
            assert exc_info.value.wamid == "wamid.test123"

    @pytest.mark.asyncio
    async def test_success_returns_url(self):
        """Successful lookup returns the media URL."""
        with FakeGraphAPI() as graph:
            fixture = graph.add_media(b"test content", "image/jpeg")
            url = await query_media_url(fixture.media_id, ACCESS_TOKEN, base_url=graph.base_url)
            assert url == graph.media_download_url(fixture.media_id)


class TestDownloadMediaErrorHandling:
    """Tests for download_media error handling."""

    @pytest.mark.asyncio
    async def test_raises_on_non_200(self):
        """Non-200 response raises WhatsAppMediaError."""
        @asynccontextmanager
        async def mock_get(*args, **kwargs):
            mock_resp = MagicMock()
            mock_resp.status = 403

            async def mock_text():
                return "Forbidden"
            mock_resp.text = mock_text
            yield mock_resp

        async with aiohttp.ClientSession() as session:
            with patch.object(session, 'get', mock_get):
                with pytest.raises(WhatsAppMediaError) as exc_info:
                    await download_media(
                        "http://example.com/media",
                        "image/jpeg",
                        ACCESS_TOKEN,
                        session=session,
                    )
                assert exc_info.value.status_code == 403

    @pytest.mark.asyncio
    async def test_raises_on_timeout(self):
        """Timeout during download raises WhatsAppMediaError."""
        from cel.testing import ROUTE_MEDIA_DOWNLOAD

        with FakeGraphAPI() as graph:
            fixture = graph.add_media(b"test content", "image/jpeg")
            graph.inject_latency(5.0, ROUTE_MEDIA_DOWNLOAD)
            short_timeout = aiohttp.ClientTimeout(total=0.1)
            with pytest.raises(WhatsAppMediaError) as exc_info:
                await download_media(
                    graph.media_download_url(fixture.media_id),
                    "image/jpeg",
                    ACCESS_TOKEN,
                    timeout=short_timeout,
                )
            assert exc_info.value.reason == "timeout"


class TestWhatsappAttachmentMediaErrorHandling:
    """Tests for WhatsappAttachment handling media lookup failures."""

    def test_file_url_none_is_allowed(self):
        """WhatsappAttachment accepts None for file_url."""
        attachment = WhatsappAttachment(
            type=None,
            title="Test",
            file_url=None,
        )
        assert attachment.file_url is None

    def test_file_url_invalid_type_raises(self):
        """WhatsappAttachment raises TypeError for non-string file_url."""
        with pytest.raises(TypeError) as exc_info:
            WhatsappAttachment(
                type=None,
                title="Test",
                file_url=123,
            )
        assert "file_url must be a string or None" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_load_image_handles_media_error_gracefully(self):
        """load_image_from_message catches WhatsAppMediaError and logs it."""
        payload = make_image_webhook_payload(wamid="wamid.test", media_id="media404")

        with FakeGraphAPI() as graph:
            attachment = await WhatsappAttachment.load_image_from_message(
                payload, ACCESS_TOKEN, "123456789",
                base_url=graph.base_url,
            )
            assert attachment is not None
            assert attachment.file_url is None
            assert "media_error" in attachment.metadata
            assert attachment.metadata["media_error"]["status_code"] == 404

    @pytest.mark.asyncio
    async def test_load_image_success(self):
        """load_image_from_message succeeds with valid media."""
        with FakeGraphAPI() as graph:
            fixture = graph.add_media(b"\xff\xd8\xff", "image/jpeg")
            payload = make_image_webhook_payload(media_id=fixture.media_id)

            attachment = await WhatsappAttachment.load_image_from_message(
                payload, ACCESS_TOKEN, "123456789",
                base_url=graph.base_url,
            )
            assert attachment is not None
            assert attachment.file_url == graph.media_download_url(fixture.media_id)
            assert "media_error" not in attachment.metadata


class TestAsyncMediaLookupNonBlocking:
    """Tests that media lookup is non-blocking (issue #138)."""

    @pytest.mark.asyncio
    async def test_concurrent_lookups_do_not_block_each_other(self):
        """Slow media lookup for user A does not block lookup for user B."""
        with FakeGraphAPI() as graph:
            fast_fixture = graph.add_media(b"fast", "image/jpeg")
            slow_fixture = graph.add_media(b"slow", "image/jpeg")

            graph.inject_latency(0.5, ROUTE_MEDIA_INFO, skip=1)

            start = asyncio.get_event_loop().time()
            results = await asyncio.gather(
                query_media_url(slow_fixture.media_id, ACCESS_TOKEN, base_url=graph.base_url),
                query_media_url(fast_fixture.media_id, ACCESS_TOKEN, base_url=graph.base_url),
            )
            elapsed = asyncio.get_event_loop().time() - start

            assert results[0] == graph.media_download_url(slow_fixture.media_id)
            assert results[1] == graph.media_download_url(fast_fixture.media_id)
            assert elapsed < 1.0

    @pytest.mark.asyncio
    async def test_timeout_does_not_hang_forever(self):
        """A lookup that times out raises quickly, not after Graph API's timeout."""
        with FakeGraphAPI() as graph:
            fixture = graph.add_media(b"content", "image/jpeg")
            graph.inject_latency(10.0, ROUTE_MEDIA_INFO)

            short_timeout = aiohttp.ClientTimeout(total=0.2)
            start = asyncio.get_event_loop().time()

            with pytest.raises(WhatsAppMediaError):
                await query_media_url(
                    fixture.media_id, ACCESS_TOKEN,
                    base_url=graph.base_url,
                    timeout=short_timeout,
                )

            elapsed = asyncio.get_event_loop().time() - start
            assert elapsed < 1.0


class TestWhatsappConnectorShutdown:
    """Tests for WhatsappConnector.shutdown() (issue #136)."""

    @pytest.mark.asyncio
    async def test_shutdown_is_async(self):
        """shutdown() is an async method."""
        connector = make_connector()
        import inspect
        assert inspect.iscoroutinefunction(connector.shutdown)

    @pytest.mark.asyncio
    async def test_shutdown_awaits_stop_dispatcher(self):
        """shutdown() awaits _stop_dispatcher()."""
        import fakeredis.aioredis
        redis = fakeredis.aioredis.FakeRedis()
        dispatcher = RedisStreamDispatcher(redis=redis)

        connector = make_connector(dispatcher=dispatcher)
        context = MagicMock(spec=MessageGatewayContext)

        with patch.object(dispatcher, 'stop', new_callable=AsyncMock) as mock_stop:
            await connector.shutdown(context)
            mock_stop.assert_called_once()

    @pytest.mark.asyncio
    async def test_shutdown_awaits_close_deduplicator(self):
        """shutdown() awaits _close_deduplicator()."""
        dedup = InMemoryDeduplicator()
        connector = make_connector(deduplicator=dedup)
        context = MagicMock(spec=MessageGatewayContext)

        with patch.object(connector, '_close_deduplicator', new_callable=AsyncMock) as mock_close:
            await connector.shutdown(context)
            mock_close.assert_called_once()

    @pytest.mark.asyncio
    async def test_shutdown_closes_session(self):
        """shutdown() closes the HTTP session."""
        connector = make_connector()
        context = MagicMock(spec=MessageGatewayContext)
        await connector._get_session()
        assert connector._session is not None

        await connector.shutdown(context)
        assert connector._session is None

    @pytest.mark.asyncio
    async def test_shutdown_completes_before_returning(self):
        """shutdown() completes all cleanup before returning (not fire-and-forget)."""
        import fakeredis.aioredis
        redis = fakeredis.aioredis.FakeRedis()
        dispatcher = RedisStreamDispatcher(redis=redis)

        connector = make_connector(dispatcher=dispatcher)
        context = MagicMock(spec=MessageGatewayContext)

        cleanup_order = []

        async def track_stop():
            await asyncio.sleep(0.1)
            cleanup_order.append("dispatcher_stopped")

        with patch.object(dispatcher, 'stop', side_effect=track_stop):
            await connector.shutdown(context)
            cleanup_order.append("shutdown_returned")

        assert cleanup_order == ["dispatcher_stopped", "shutdown_returned"]


class TestMessageGatewayAsyncShutdown:
    """Tests that MessageGateway handles async connector.shutdown()."""

    @pytest.mark.asyncio
    async def test_gateway_awaits_async_shutdown(self):
        """MessageGateway.__shutdown awaits async connector shutdown methods."""
        connector = make_connector()
        gateway = MessageGateway()
        gateway.register_connector(connector)

        shutdown_called = []

        async def mock_shutdown(context):
            await asyncio.sleep(0.05)
            shutdown_called.append(True)

        with patch.object(connector, 'shutdown', side_effect=mock_shutdown):
            await gateway._MessageGateway__shutdown()

        assert shutdown_called == [True]

    @pytest.mark.asyncio
    async def test_gateway_calls_sync_shutdown(self):
        """MessageGateway.__shutdown still works with sync connector shutdown."""
        connector = make_connector()

        def sync_shutdown(context):
            pass

        with patch.object(connector, 'shutdown', side_effect=sync_shutdown):
            gateway = MessageGateway()
            gateway.register_connector(connector)
            await gateway._MessageGateway__shutdown()


class TestConfigurableTimeout:
    """Tests for configurable media timeout."""

    @pytest.mark.asyncio
    async def test_timeout_from_parameter(self):
        """Timeout can be passed as a parameter."""
        with FakeGraphAPI() as graph:
            fixture = graph.add_media(b"content", "image/jpeg")
            graph.inject_latency(0.5, ROUTE_MEDIA_INFO)
            short_timeout = aiohttp.ClientTimeout(total=0.1)

            with pytest.raises(WhatsAppMediaError) as exc_info:
                await query_media_url(
                    fixture.media_id, ACCESS_TOKEN,
                    base_url=graph.base_url,
                    timeout=short_timeout,
                )
            assert exc_info.value.reason == "timeout"

    @pytest.mark.asyncio
    async def test_default_timeout_from_env(self, monkeypatch):
        """Default timeout is configurable via CEL_WHATSAPP_MEDIA_TIMEOUT env var."""
        monkeypatch.setenv("CEL_WHATSAPP_MEDIA_TIMEOUT", "0.1")

        import importlib
        from cel.connectors.whatsapp.model import media_utils
        importlib.reload(media_utils)

        assert media_utils.DEFAULT_TIMEOUT_SECONDS == 0.1
        assert media_utils.DEFAULT_TIMEOUT.total == 0.1
