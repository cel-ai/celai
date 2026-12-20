"""
PERF-01: Tests for async HTTP/LLM improvements and pooled WhatsApp ClientSession.

This module tests:
1. blend_message uses async ainvoke (non-blocking)
2. media_utils async functions with timeouts, errors, and session reuse
3. WhatsappConnector pooled ClientSession lifecycle
"""
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
import aiohttp
import pytest

from cel.assistants.macaw.macaw_inference_context import MacawNlpInferenceContext
from cel.assistants.macaw.macaw_nlp import blend_message
from cel.assistants.macaw.macaw_settings import MacawSettings
from cel.connectors.whatsapp.model.media_utils import (
    DEFAULT_TIMEOUT,
    delete_media,
    download_media,
    query_media_url,
    upload_media,
)
from cel.connectors.whatsapp.whatsapp_connector import (
    DEFAULT_SESSION_TIMEOUT,
    WhatsappConnector,
)
from cel.gateway.model.conversation_lead import ConversationLead
from cel.stores.history.history_inmemory_provider import InMemoryHistoryProvider
from cel.stores.state.state_inmemory_provider import InMemoryStateProvider


# ==============================================================================
# 1. Test blend_message uses async ainvoke
# ==============================================================================

class TestBlendMessageAsyncAinvoke:
    """Tests that blend_message uses await llm.ainvoke() instead of sync invoke."""

    @pytest.mark.asyncio
    async def test_blend_message_calls_ainvoke_not_invoke(self):
        """Verify blend_message calls ainvoke (async) rather than invoke (sync)."""
        mock_llm_instance = MagicMock()
        mock_llm_instance.ainvoke = AsyncMock(
            return_value=MagicMock(content="Blended message")
        )
        mock_llm_instance.invoke = MagicMock()

        mock_llm_class = MagicMock(return_value=mock_llm_instance)

        ctx = MacawNlpInferenceContext(
            lead=ConversationLead(),
            prompt="Test prompt",
            history_store=InMemoryHistoryProvider(),
            state_store=InMemoryStateProvider(),
            settings=MacawSettings(),
            llm=mock_llm_class,
        )

        result = await blend_message(ctx, message="Test message")

        mock_llm_instance.ainvoke.assert_called_once()
        mock_llm_instance.invoke.assert_not_called()
        assert result == "Blended message"

    @pytest.mark.asyncio
    async def test_blend_message_does_not_block_event_loop(self):
        """Verify blend_message doesn't block the event loop during LLM call."""
        call_times = []

        async def mock_ainvoke(messages):
            call_times.append(("ainvoke_start", asyncio.get_event_loop().time()))
            await asyncio.sleep(0.01)
            call_times.append(("ainvoke_end", asyncio.get_event_loop().time()))
            return MagicMock(content="Result")

        mock_llm_instance = MagicMock()
        mock_llm_instance.ainvoke = mock_ainvoke
        mock_llm_class = MagicMock(return_value=mock_llm_instance)

        ctx = MacawNlpInferenceContext(
            lead=ConversationLead(),
            prompt="Test prompt",
            history_store=InMemoryHistoryProvider(),
            state_store=InMemoryStateProvider(),
            settings=MacawSettings(),
            llm=mock_llm_class,
        )

        async def concurrent_task():
            call_times.append(("concurrent", asyncio.get_event_loop().time()))

        await asyncio.gather(
            blend_message(ctx, message="Test"),
            concurrent_task(),
        )

        ainvoke_start = next(t for name, t in call_times if name == "ainvoke_start")
        ainvoke_end = next(t for name, t in call_times if name == "ainvoke_end")
        concurrent = next(t for name, t in call_times if name == "concurrent")

        assert ainvoke_start <= concurrent <= ainvoke_end, \
            "concurrent task should run while ainvoke is awaited"


# ==============================================================================
# 2. Test media_utils async functions
# ==============================================================================

class TestMediaUtilsAsync:
    """Tests for async media_utils functions with timeouts, errors, session reuse."""

    @pytest.mark.asyncio
    async def test_query_media_url_uses_provided_session(self):
        """Verify query_media_url reuses the provided session."""
        mock_response = AsyncMock()
        mock_response.status = 200
        mock_response.read = AsyncMock(return_value=b'{"url": "https://example.com/media"}')
        mock_response.json = AsyncMock(return_value={"url": "https://example.com/media"})
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=None)

        mock_session = MagicMock(spec=aiohttp.ClientSession)
        mock_session.get = MagicMock(return_value=mock_response)

        url = await query_media_url(
            "media123", "token123", base_url="http://test.local", session=mock_session
        )

        mock_session.get.assert_called_once()
        assert url == "https://example.com/media"

    @pytest.mark.asyncio
    async def test_query_media_url_creates_session_when_none_provided(self):
        """Verify query_media_url creates a temporary session when none provided."""
        mock_response = AsyncMock()
        mock_response.status = 200
        mock_response.read = AsyncMock(return_value=b'{"url": "https://example.com/media"}')
        mock_response.json = AsyncMock(return_value={"url": "https://example.com/media"})

        with patch("aiohttp.ClientSession") as mock_session_class:
            mock_session = AsyncMock()
            mock_session.get = MagicMock(return_value=mock_response)
            mock_response.__aenter__ = AsyncMock(return_value=mock_response)
            mock_response.__aexit__ = AsyncMock(return_value=None)
            mock_session.__aenter__ = AsyncMock(return_value=mock_session)
            mock_session.__aexit__ = AsyncMock(return_value=None)
            mock_session_class.return_value = mock_session

            url = await query_media_url("media123", "token123", base_url="http://test.local")

            mock_session_class.assert_called_once()
            assert url == "https://example.com/media"

    @pytest.mark.asyncio
    async def test_query_media_url_raises_on_error(self):
        """Verify query_media_url raises WhatsAppMediaError on non-200 response."""
        from cel.connectors.whatsapp.errors import WhatsAppMediaError

        mock_response = AsyncMock()
        mock_response.status = 404
        mock_response.read = AsyncMock(return_value=b'{"error": "Not found"}')
        mock_response.json = AsyncMock(return_value={"error": "Not found"})
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=None)

        mock_session = MagicMock(spec=aiohttp.ClientSession)
        mock_session.get = MagicMock(return_value=mock_response)

        with pytest.raises(WhatsAppMediaError) as exc_info:
            await query_media_url(
                "media123", "token123", base_url="http://test.local", session=mock_session
            )

        assert exc_info.value.status_code == 404
        assert exc_info.value.media_id == "media123"

    @pytest.mark.asyncio
    async def test_download_media_uses_provided_session(self):
        """Verify download_media reuses the provided session."""
        mock_response = AsyncMock()
        mock_response.status = 200
        mock_response.read = AsyncMock(return_value=b"file content")
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=None)

        mock_session = MagicMock(spec=aiohttp.ClientSession)
        mock_session.get = MagicMock(return_value=mock_response)

        with patch("builtins.open", MagicMock()):
            path = await download_media(
                "http://test.local/media",
                "image/png",
                "token123",
                file_path="/tmp/test",
                session=mock_session,
            )

        mock_session.get.assert_called_once()
        assert path == "/tmp/test.png"

    @pytest.mark.asyncio
    async def test_upload_media_uses_provided_session(self, tmp_path):
        """Verify upload_media reuses the provided session."""
        test_file = tmp_path / "test.png"
        test_file.write_bytes(b"\x89PNG test data")

        mock_response = AsyncMock()
        mock_response.status = 200
        mock_response.json = AsyncMock(return_value={"id": "uploaded123"})
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=None)

        mock_session = MagicMock(spec=aiohttp.ClientSession)
        mock_session.post = MagicMock(return_value=mock_response)

        result = await upload_media(
            str(test_file),
            "token123",
            "phone123",
            base_url="http://test.local",
            session=mock_session,
        )

        mock_session.post.assert_called_once()
        assert result == {"id": "uploaded123"}

    @pytest.mark.asyncio
    async def test_delete_media_uses_provided_session(self):
        """Verify delete_media reuses the provided session."""
        mock_response = AsyncMock()
        mock_response.status = 200
        mock_response.json = AsyncMock(return_value={"success": True})
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=None)

        mock_session = MagicMock(spec=aiohttp.ClientSession)
        mock_session.delete = MagicMock(return_value=mock_response)

        result = await delete_media(
            "media123", "token123", base_url="http://test.local", session=mock_session
        )

        mock_session.delete.assert_called_once()
        assert result == {"success": True}

    def test_default_timeout_is_configured(self):
        """Verify default timeout values are reasonable."""
        assert DEFAULT_TIMEOUT.total == 30
        assert DEFAULT_TIMEOUT.connect == 10


# ==============================================================================
# 3. Test WhatsappConnector pooled ClientSession lifecycle
# ==============================================================================

class TestWhatsappConnectorPooledSession:
    """Tests for WhatsappConnector pooled ClientSession lifecycle."""

    def test_session_is_none_initially(self):
        """Verify session is None before startup."""
        connector = WhatsappConnector(token="test", phone_number_id="123")
        assert connector._session is None

    @pytest.mark.asyncio
    async def test_get_session_creates_session_lazily(self):
        """Verify _get_session creates session on first call."""
        connector = WhatsappConnector(token="test", phone_number_id="123")
        assert connector._session is None

        session = await connector._get_session()

        assert session is not None
        assert isinstance(session, aiohttp.ClientSession)
        assert not session.closed
        assert connector._session is session

        await connector._close_session()

    @pytest.mark.asyncio
    async def test_get_session_reuses_existing_session(self):
        """Verify _get_session returns the same session on subsequent calls."""
        connector = WhatsappConnector(token="test", phone_number_id="123")

        session1 = await connector._get_session()
        session2 = await connector._get_session()

        assert session1 is session2

        await connector._close_session()

    @pytest.mark.asyncio
    async def test_close_session_cleans_up(self):
        """Verify _close_session closes and nullifies the session."""
        connector = WhatsappConnector(token="test", phone_number_id="123")

        session = await connector._get_session()
        assert not session.closed

        await connector._close_session()

        assert connector._session is None

    @pytest.mark.asyncio
    async def test_get_session_recreates_after_close(self):
        """Verify _get_session creates a new session after close."""
        connector = WhatsappConnector(token="test", phone_number_id="123")

        session1 = await connector._get_session()
        await connector._close_session()

        session2 = await connector._get_session()

        assert session1 is not session2
        assert not session2.closed

        await connector._close_session()

    @pytest.mark.asyncio
    async def test_session_used_across_multiple_outbound_calls(self):
        """Verify the same session is used across multiple outbound methods."""
        connector = WhatsappConnector(token="test", phone_number_id="123")
        sessions_used = []

        original_get_session = connector._get_session

        async def tracking_get_session():
            session = await original_get_session()
            sessions_used.append(session)
            return session

        connector._get_session = tracking_get_session

        mock_response = AsyncMock()
        mock_response.status = 200
        mock_response.json = AsyncMock(return_value={"success": True})
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=None)

        with patch.object(aiohttp.ClientSession, "post", return_value=mock_response):
            from cel.connectors.whatsapp import WhatsappLead

            lead = WhatsappLead(phone="15551234567", connector=connector)

            await connector.send_text_message(lead, "Message 1")
            await connector.send_text_message(lead, "Message 2")
            await connector.send_text_message(lead, "Message 3")

        assert len(sessions_used) == 3
        assert sessions_used[0] is sessions_used[1] is sessions_used[2]

        await connector._close_session()

    @pytest.mark.asyncio
    async def test_concurrent_get_session_calls_create_single_session(self):
        """Verify concurrent _get_session calls don't race to create multiple sessions."""
        connector = WhatsappConnector(token="test", phone_number_id="123")

        sessions = await asyncio.gather(
            connector._get_session(),
            connector._get_session(),
            connector._get_session(),
        )

        assert all(s is sessions[0] for s in sessions)

        await connector._close_session()

    def test_default_session_timeout_is_configured(self):
        """Verify default session timeout values are reasonable."""
        assert DEFAULT_SESSION_TIMEOUT.total == 30
        assert DEFAULT_SESSION_TIMEOUT.connect == 10

    @pytest.mark.asyncio
    async def test_startup_creates_session(self):
        """Verify startup() creates the session proactively."""
        connector = WhatsappConnector(token="test", phone_number_id="123")

        await connector._create_session()

        assert connector._session is not None
        assert not connector._session.closed

        await connector._close_session()

    @pytest.mark.asyncio
    async def test_multiple_close_calls_are_safe(self):
        """Verify calling _close_session multiple times is safe (idempotent)."""
        connector = WhatsappConnector(token="test", phone_number_id="123")

        await connector._get_session()
        await connector._close_session()
        await connector._close_session()
        await connector._close_session()

        assert connector._session is None

    @pytest.mark.asyncio
    async def test_session_lock_prevents_race_conditions(self):
        """Verify session lock prevents race conditions during create/close."""
        connector = WhatsappConnector(token="test", phone_number_id="123")

        async def create_and_use():
            session = await connector._get_session()
            await asyncio.sleep(0.001)
            return session

        async def close_session():
            await asyncio.sleep(0.0005)
            await connector._close_session()

        results = await asyncio.gather(
            create_and_use(),
            create_and_use(),
            close_session(),
            create_and_use(),
            return_exceptions=True,
        )

        exceptions = [r for r in results if isinstance(r, Exception)]
        assert len(exceptions) == 0, f"Unexpected exceptions: {exceptions}"

        if connector._session is not None:
            await connector._close_session()
