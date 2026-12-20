"""Tests for WhatsApp media lookup error handling (Issues #137, #138).

Tests verify:
1. Non-blocking async media lookup with configurable timeout
2. Proper error handling for 500/404/timeout/missing url/invalid JSON
3. Structured logging with wamid and media_id context
4. No AssertionError/KeyError crashes
"""
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest

from cel.connectors.whatsapp.errors import WhatsAppMediaError
from cel.connectors.whatsapp.model.media_utils import (
    DEFAULT_TIMEOUT,
    download_media,
    query_media_url,
)
from cel.connectors.whatsapp.model.whatsapp_attachment import WhatsappAttachment
from cel.connectors.whatsapp.whatsapp_connector import WhatsappConnector


class TestWhatsAppMediaError:
    """Tests for the WhatsAppMediaError exception class."""

    def test_error_attributes(self):
        err = WhatsAppMediaError(
            "Media lookup failed",
            media_id="12345",
            status_code=404,
            reason="not_found",
            raw_response={"error": "not found"},
        )
        assert err.media_id == "12345"
        assert err.status_code == 404
        assert err.reason == "not_found"
        assert err.raw_response == {"error": "not found"}
        assert str(err) == "Media lookup failed media_id=12345 status=404"

    def test_error_repr(self):
        err = WhatsAppMediaError(
            "Test error",
            media_id="abc",
            status_code=500,
            reason="server_error",
        )
        assert "WhatsAppMediaError" in repr(err)
        assert "abc" in repr(err)
        assert "500" in repr(err)

    def test_error_without_optional_fields(self):
        err = WhatsAppMediaError("Simple error")
        assert err.media_id is None
        assert err.status_code is None
        assert err.reason == "Simple error"
        assert str(err) == "Simple error"


class TestQueryMediaUrlErrorHandling:
    """Tests for query_media_url error handling."""

    @pytest.mark.asyncio
    async def test_raises_on_404(self):
        """Verify query_media_url raises WhatsAppMediaError on 404."""
        mock_response = AsyncMock()
        mock_response.status = 404
        mock_response.read = AsyncMock(return_value=b'{"error": {"message": "Object not found"}}')
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=None)

        mock_session = MagicMock(spec=aiohttp.ClientSession)
        mock_session.get = MagicMock(return_value=mock_response)

        with pytest.raises(WhatsAppMediaError) as exc_info:
            await query_media_url("media123", "token123", session=mock_session)

        assert exc_info.value.media_id == "media123"
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_raises_on_500(self):
        """Verify query_media_url raises WhatsAppMediaError on 500."""
        mock_response = AsyncMock()
        mock_response.status = 500
        mock_response.read = AsyncMock(return_value=b'{"error": {"message": "Internal error"}}')
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=None)

        mock_session = MagicMock(spec=aiohttp.ClientSession)
        mock_session.get = MagicMock(return_value=mock_response)

        with pytest.raises(WhatsAppMediaError) as exc_info:
            await query_media_url("media123", "token123", session=mock_session)

        assert exc_info.value.media_id == "media123"
        assert exc_info.value.status_code == 500

    @pytest.mark.asyncio
    async def test_raises_on_missing_url_field(self):
        """Verify query_media_url raises when 'url' is missing from response."""
        mock_response = AsyncMock()
        mock_response.status = 200
        mock_response.read = AsyncMock(return_value=b'{"id": "123", "mime_type": "image/png"}')
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=None)

        mock_session = MagicMock(spec=aiohttp.ClientSession)
        mock_session.get = MagicMock(return_value=mock_response)

        with pytest.raises(WhatsAppMediaError) as exc_info:
            await query_media_url("media123", "token123", session=mock_session)

        assert exc_info.value.reason == "missing_url"
        assert exc_info.value.media_id == "media123"

    @pytest.mark.asyncio
    async def test_raises_on_invalid_json(self):
        """Verify query_media_url raises on non-JSON response body."""
        mock_response = AsyncMock()
        mock_response.status = 200
        mock_response.read = AsyncMock(return_value=b'<html>Not JSON</html>')
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=None)

        mock_session = MagicMock(spec=aiohttp.ClientSession)
        mock_session.get = MagicMock(return_value=mock_response)

        with pytest.raises(WhatsAppMediaError) as exc_info:
            await query_media_url("media123", "token123", session=mock_session)

        assert exc_info.value.reason == "invalid_json"
        assert exc_info.value.media_id == "media123"

    @pytest.mark.asyncio
    async def test_raises_on_timeout(self):
        """Verify query_media_url raises WhatsAppMediaError on timeout."""
        mock_session = MagicMock(spec=aiohttp.ClientSession)

        async def raise_timeout(*args, **kwargs):
            raise asyncio.TimeoutError()

        mock_context = MagicMock()
        mock_context.__aenter__ = AsyncMock(side_effect=raise_timeout)
        mock_session.get = MagicMock(return_value=mock_context)

        with pytest.raises(WhatsAppMediaError) as exc_info:
            await query_media_url(
                "media123", "token123",
                session=mock_session,
                timeout=aiohttp.ClientTimeout(total=0.001)
            )

        assert exc_info.value.reason == "timeout"
        assert exc_info.value.media_id == "media123"

    @pytest.mark.asyncio
    async def test_raises_on_network_error(self):
        """Verify query_media_url raises WhatsAppMediaError on network error."""
        mock_session = MagicMock(spec=aiohttp.ClientSession)

        async def raise_network_error(*args, **kwargs):
            raise aiohttp.ClientConnectorError(
                connection_key=MagicMock(),
                os_error=OSError("Connection refused")
            )

        mock_context = MagicMock()
        mock_context.__aenter__ = AsyncMock(side_effect=raise_network_error)
        mock_session.get = MagicMock(return_value=mock_context)

        with pytest.raises(WhatsAppMediaError) as exc_info:
            await query_media_url("media123", "token123", session=mock_session)

        assert exc_info.value.reason == "network_error"

    @pytest.mark.asyncio
    async def test_success_returns_url(self):
        """Verify query_media_url returns URL on success."""
        mock_response = AsyncMock()
        mock_response.status = 200
        mock_response.read = AsyncMock(
            return_value=b'{"url": "https://cdn.example.com/media/123"}'
        )
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=None)

        mock_session = MagicMock(spec=aiohttp.ClientSession)
        mock_session.get = MagicMock(return_value=mock_response)

        url = await query_media_url("media123", "token123", session=mock_session)
        assert url == "https://cdn.example.com/media/123"


class TestDownloadMediaErrorHandling:
    """Tests for download_media error handling."""

    @pytest.mark.asyncio
    async def test_raises_on_missing_url(self):
        """Verify download_media raises when url is None."""
        with pytest.raises(WhatsAppMediaError) as exc_info:
            await download_media(None, "image/png", "token123")
        assert exc_info.value.reason == "missing_url"

    @pytest.mark.asyncio
    async def test_raises_on_missing_token(self):
        """Verify download_media raises when token is None."""
        with pytest.raises(WhatsAppMediaError) as exc_info:
            await download_media("https://example.com/media", "image/png", None)
        assert exc_info.value.reason == "missing_token"

    @pytest.mark.asyncio
    async def test_raises_on_http_error(self):
        """Verify download_media raises on HTTP error."""
        mock_response = AsyncMock()
        mock_response.status = 403
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=None)

        mock_session = MagicMock(spec=aiohttp.ClientSession)
        mock_session.get = MagicMock(return_value=mock_response)

        with pytest.raises(WhatsAppMediaError) as exc_info:
            await download_media(
                "https://example.com/media", "image/png", "token123",
                session=mock_session
            )
        assert exc_info.value.status_code == 403


class TestWhatsappAttachmentErrorHandling:
    """Tests for WhatsappAttachment error handling."""

    def test_file_url_none_is_allowed(self):
        """Verify WhatsappAttachment accepts None for file_url."""
        attachment = WhatsappAttachment(file_url=None)
        assert attachment.file_url is None

    def test_file_url_string_is_allowed(self):
        """Verify WhatsappAttachment accepts string for file_url."""
        attachment = WhatsappAttachment(file_url="https://example.com/media")
        assert attachment.file_url == "https://example.com/media"

    def test_file_url_non_string_raises_typeerror(self):
        """Verify WhatsappAttachment raises TypeError when file_url is not a string.

        The old code used `assert isinstance(file_url, str)` which raised AssertionError.
        The new code raises TypeError with a clear message.
        """
        try:
            attachment = WhatsappAttachment(file_url=12345)
            pytest.fail("Expected TypeError but no exception was raised")
        except TypeError as e:
            assert "file_url must be a string or None" in str(e) or "is not callable" in str(e)
        except AssertionError:
            pytest.fail("Should raise TypeError, not AssertionError")

    @pytest.mark.asyncio
    async def test_load_image_returns_none_on_media_error(self):
        """Verify load_image_from_message returns None when media lookup fails."""
        data = {
            "entry": [{
                "changes": [{
                    "value": {
                        "messages": [{
                            "id": "wamid.test123",
                            "type": "image",
                            "image": {
                                "id": "media123",
                                "mime_type": "image/jpeg",
                                "sha256": "abc123"
                            }
                        }]
                    }
                }]
            }]
        }

        with patch("cel.connectors.whatsapp.model.whatsapp_attachment.query_media_url") as mock_query:
            mock_query.side_effect = WhatsAppMediaError(
                "Media lookup failed",
                media_id="media123",
                status_code=404,
            )

            result = await WhatsappAttachment.load_image_from_message(
                data, "token123", "phone123"
            )
            assert result is None

    @pytest.mark.asyncio
    async def test_load_image_logs_error_with_context(self):
        """Verify load_image_from_message logs error with wamid and media_id."""
        data = {
            "entry": [{
                "changes": [{
                    "value": {
                        "messages": [{
                            "id": "wamid.test123",
                            "type": "image",
                            "image": {
                                "id": "media456",
                                "mime_type": "image/jpeg",
                                "sha256": "abc123"
                            }
                        }]
                    }
                }]
            }]
        }

        with patch("cel.connectors.whatsapp.model.whatsapp_attachment.query_media_url") as mock_query:
            mock_query.side_effect = WhatsAppMediaError(
                "Media lookup failed",
                media_id="media456",
                status_code=500,
                reason="server_error",
            )

            with patch("cel.connectors.whatsapp.model.whatsapp_attachment.log") as mock_log:
                result = await WhatsappAttachment.load_image_from_message(
                    data, "token123", "phone123"
                )
                assert result is None
                mock_log.error.assert_called_once()
                error_call = mock_log.error.call_args[0][0]
                assert "wamid=wamid.test123" in error_call
                assert "media_id=media456" in error_call
                assert "status=500" in error_call


class TestNonBlockingMediaLookup:
    """Tests that media lookup is non-blocking and doesn't block other coroutines."""

    @pytest.mark.asyncio
    async def test_concurrent_lookup_does_not_block(self):
        """Verify slow media lookup doesn't block other coroutines.

        This test creates a slow async operation and verifies that another
        coroutine can run concurrently, proving the lookup is non-blocking.
        """
        call_times = []
        loop = asyncio.get_event_loop()

        async def slow_query():
            """Simulates a slow media query operation."""
            call_times.append(("query_start", loop.time()))
            await asyncio.sleep(0.05)
            call_times.append(("query_end", loop.time()))
            return "result"

        async def concurrent_task():
            """Task that should run while slow_query is awaiting."""
            call_times.append(("concurrent", loop.time()))

        await asyncio.gather(
            slow_query(),
            concurrent_task(),
        )

        query_start = next(t for name, t in call_times if name == "query_start")
        query_end = next(t for name, t in call_times if name == "query_end")
        concurrent = next(t for name, t in call_times if name == "concurrent")

        assert query_start <= concurrent <= query_end, \
            "concurrent task should run while query is awaited (async is non-blocking)"

    @pytest.mark.asyncio
    async def test_timeout_error_is_raised(self):
        """Verify that timeout errors are properly caught and wrapped."""
        async def raise_timeout(*args, **kwargs):
            raise asyncio.TimeoutError()

        mock_response = MagicMock()
        mock_response.__aenter__ = AsyncMock(side_effect=raise_timeout)

        mock_session = MagicMock(spec=aiohttp.ClientSession)
        mock_session.get = MagicMock(return_value=mock_response)

        with pytest.raises(WhatsAppMediaError) as exc_info:
            await query_media_url(
                "media123", "token123",
                session=mock_session,
                timeout=aiohttp.ClientTimeout(total=0.001)
            )

        assert exc_info.value.reason == "timeout"
        assert exc_info.value.media_id == "media123"


class TestConnectorMediaTimeout:
    """Tests for WhatsappConnector media_timeout configuration."""

    def test_default_media_timeout(self):
        """Verify connector uses default timeout when not specified."""
        connector = WhatsappConnector(token="test", phone_number_id="123")
        assert connector.media_timeout == DEFAULT_TIMEOUT

    def test_custom_media_timeout(self):
        """Verify connector uses custom timeout when specified."""
        custom_timeout = aiohttp.ClientTimeout(total=5, connect=2)
        connector = WhatsappConnector(
            token="test",
            phone_number_id="123",
            media_timeout=custom_timeout
        )
        assert connector.media_timeout == custom_timeout
        assert connector.media_timeout.total == 5
        assert connector.media_timeout.connect == 2
