"""
Unofficial Python wrapper for the WhatsApp Cloud API.
"""
from __future__ import annotations
import asyncio
import hashlib
import hmac
import json
import re
import ssl as ssl_lib
from typing import Any, BinaryIO, Callable, Dict, Optional
import aiohttp
from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import JSONResponse
from loguru import logger as log
import shortuuid
from cel.connectors._common import hash_token
from cel.connectors.whatsapp.components.list_item import ListItem
from cel.gateway.model.base_connector import BaseConnector
from cel.connectors.whatsapp.components.reply_button import ReplyButton
from cel.connectors.whatsapp.constants import BASE_URL
from cel.connectors.whatsapp.model.whatsapp_lead import WhatsappLead
from cel.connectors.whatsapp.model.whatsapp_message import WhatsappMessage
from cel.connectors.whatsapp.utils import build_headers
from cel.gateway.message_gateway import StreamMode
from cel.gateway.model.message_gateway_context import MessageGatewayContext
from cel.gateway.model.outgoing import OutgoingMessage,\
                                            OutgoingMessageType,\
                                            OutgoingLinkMessage,\
                                            OutgoingSelectMessage,\
                                            OutgoingTextMessage
from cel.gateway.model.outgoing.outgoing_message_buttons import OutgoingButtonsMessage
from cel.message_enhancers.whatsapp_markdown_enhancer import WHATSAPP_TEXT_MAX_LENGTH, split_whatsapp_text
from .functions.utils import changed_field, is_message, is_reaction
from .deduplication import (
    MessageDeduplicator,
    NoOpDeduplicator,
    extract_wamid,
)
from .dispatcher import (
    TaskDispatcher,
    BackgroundTasksDispatcher,
    RedisStreamDispatcher,
)


DEFAULT_SESSION_TIMEOUT = aiohttp.ClientTimeout(total=30, connect=10)
# Read receipts and typing indicators run inline before a turn, so a slow
# Cloud API must not hold the reply for the full session timeout.
READ_STATUS_TIMEOUT = aiohttp.ClientTimeout(total=10, connect=5)
# Meta hides the typing indicator after ~25 seconds.
DEFAULT_TYPING_REFRESH_INTERVAL = 20.0




async def nothing(*args):
    pass


# Cloud API limits (list title/body verified against Meta on 2026-12-07)
LIST_ROW_TITLE_LIMIT = 24
LIST_ROW_DESCRIPTION_LIMIT = 72
LIST_MAX_ROWS = 10
SECTION_TITLE_LIMIT = 24
REPLY_BUTTON_TITLE_LIMIT = 20
HEADER_TEXT_LIMIT = 60
FOOTER_TEXT_LIMIT = 60
TEXT_BODY_LIMIT = WHATSAPP_TEXT_MAX_LENGTH


def _context_fields(reply_to: str | None) -> dict:
    return {"context": {"message_id": reply_to}} if reply_to else {}


def _text_header(header: str | None) -> dict | None:
    return {"type": "text", "text": header[:HEADER_TEXT_LIMIT]} if header else None


def _media_header(header: str | None, header_image_url: str | None) -> dict | None:
    if header_image_url:
        return {"type": "image", "image": {"link": header_image_url}}
    return _text_header(header)


def _footer(footer: str | None) -> dict | None:
    return {"text": footer[:FOOTER_TEXT_LIMIT]} if footer else None


def _drop_none(data: dict) -> dict:
    return {key: value for key, value in data.items() if value is not None}


SIGNATURE_HEADER = "X-Hub-Signature-256"
SIGNATURE_PREFIX = "sha256="
_SIGNATURE_HEX = re.compile(r"[0-9a-fA-F]{64}")

UNSIGNED_WEBHOOK_WARNING = (
    "WhatsappConnector is running without webhook message signature verification "
    "(app_secret not set). This is currently a warning but will become a hard failure "
    "in a future version."
)
UNVERIFIED_TLS_WARNING = (
    "WhatsappConnector is running without TLS certificate verification "
    "(ssl=False and neither ssl_context nor ca_bundle_path set). This is currently a "
    "warning but will become a hard failure in a future version."
)


def _resolve_ssl(ssl: bool,
                 ssl_context: ssl_lib.SSLContext | None,
                 ca_bundle_path: str | None) -> bool | ssl_lib.SSLContext:
    """Returns the value to pass to `aiohttp.TCPConnector(ssl=...)`.

    `ssl_context` and `ca_bundle_path` are mutually exclusive; either one
    enables verification regardless of `ssl`.
    """
    if ssl_context is not None and ca_bundle_path:
        raise ValueError("Pass either ssl_context or ca_bundle_path, not both")
    if ssl_context is not None:
        if not isinstance(ssl_context, ssl_lib.SSLContext):
            raise TypeError("ssl_context must be an instance of ssl.SSLContext")
        return ssl_context
    if ca_bundle_path:
        return ssl_lib.create_default_context(cafile=ca_bundle_path)
    return bool(ssl)


def verify_signature(app_secret: str, raw_body: bytes, header: str | None) -> bool | None:
    """Checks a Meta `X-Hub-Signature-256` header against the raw request body.

    Returns None when the header is missing or malformed, False when it does
    not match, and True when it matches.
    """
    if not header or not header.startswith(SIGNATURE_PREFIX):
        return None
    received = header[len(SIGNATURE_PREFIX):].strip()
    if not _SIGNATURE_HEX.fullmatch(received):
        return None
    expected = hmac.new(app_secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, received.lower())


class WhatsappConnector(BaseConnector):
    def __init__(self,
                 token: str = None,
                 phone_number_id: str = None,
                 allowed_numbers: list[str] = None,
                 endpoint_prefix: str = None,
                 stream_mode: StreamMode = StreamMode.SENTENCE,
                 verify_token: str = None,
                 ssl: bool = False,
                 app_secret: str | None = None,
                 ssl_context: ssl_lib.SSLContext | None = None,
                 ca_bundle_path: str | None = None,
                 deduplicator: MessageDeduplicator | None = None,
                 dispatcher: TaskDispatcher | None = None,
                 base_url: str | None = None,
                 enable_typing_indicator: bool = True,
                 typing_refresh_interval: float = DEFAULT_TYPING_REFRESH_INTERVAL):
        """
        Initialize the Async WhatsApp Cloud API Connector with the Meta Access Token and the Phone Number Id

        Args:
            - token[str]: The Meta Access Token
            - phone_number_id[str]: The Meta Phone Number Id
            - verify_token[str]: The verification token, defaults to a random string
            - webhook_prefix[str]: The prefix for the webhook, defaults to "/whatsapp"
            - stream_mode[StreamMode]: The stream mode for the gateway, defaults to StreamMode.SENTENCE
            - ssl[bool]: Verify TLS certificates on Cloud API calls, defaults to False.
              Ignored when ssl_context or ca_bundle_path is set.
            - app_secret[str]: The Meta App Secret. When set, webhooks without a valid
              X-Hub-Signature-256 header are rejected.
            - ssl_context[ssl.SSLContext]: SSL context for Cloud API calls.
            - ca_bundle_path[str]: CA bundle file used to verify Cloud API certificates.
              Mutually exclusive with ssl_context.
            - deduplicator[MessageDeduplicator]: Optional deduplicator for webhook messages.
              When set, duplicate wamids (Meta at-least-once retries) are dropped before
              processing. Defaults to NoOpDeduplicator (no deduplication).
            - dispatcher[TaskDispatcher]: Optional task dispatcher for webhook processing.
              When set, used instead of FastAPI BackgroundTasks. Use RedisStreamDispatcher
              for durable, pod-restart-safe task processing. When None, BackgroundTasks
              is used (default, backward compatible).
            - base_url[str]: Graph API base URL including the version, e.g.
              "https://graph.facebook.com/v25.0". Defaults to Meta's Graph API.
              Point it at a local fake (see cel.testing) to run offline.
            - enable_typing_indicator[bool]: Show the WhatsApp typing indicator while an
              incoming message is processed, defaults to True. When False, incoming
              messages are only marked as read.
            - typing_refresh_interval[float]: Seconds between typing indicator refreshes
              while processing, defaults to 20.0. Meta hides the indicator after ~25
              seconds. Must be > 0 when enable_typing_indicator is True.
        """

        # Verify the token and phone number id
        assert token is not None, "Token not provided"
        assert phone_number_id is not None, "Phone number id not provided"
        # assert verify_token is not None, "Verify token not provided"
        if enable_typing_indicator and not typing_refresh_interval > 0:
            raise ValueError("typing_refresh_interval must be > 0 when enable_typing_indicator is True")

        self.token = token
        self.phone_number_id = phone_number_id
        self.allowed_numbers = allowed_numbers
        self.base_url = (base_url or BASE_URL).rstrip("/")
        self.url = f"{self.base_url}/{phone_number_id}/messages"
        self.verify_token = verify_token or shortuuid.uuid()
        self.endpoint_prefix = endpoint_prefix or "/whatsapp"
        self.stream_mode = stream_mode
        self.verification_handler = nothing
        self.app_secret = app_secret.strip() if app_secret and app_secret.strip() else None
        self.ssl = _resolve_ssl(ssl, ssl_context, ca_bundle_path)
        self.deduplicator = deduplicator or NoOpDeduplicator()
        self.dispatcher = dispatcher
        self.enable_typing_indicator = bool(enable_typing_indicator)
        self.typing_refresh_interval = float(typing_refresh_interval)
        self._session: Optional[aiohttp.ClientSession] = None
        self._session_lock = asyncio.Lock()
        log.debug("Whatsapp Connector initialized")

    async def _get_session(self) -> aiohttp.ClientSession:
        """Get the pooled HTTP session, creating it lazily if needed.

        Thread-safe lazy initialization ensures that if an outbound method is
        called before startup() runs, a session is still available.
        """
        if self._session is not None and not self._session.closed:
            return self._session
        async with self._session_lock:
            if self._session is None or self._session.closed:
                connector = aiohttp.TCPConnector(ssl=self.ssl)
                self._session = aiohttp.ClientSession(
                    connector=connector,
                    timeout=DEFAULT_SESSION_TIMEOUT
                )
                log.debug("WhatsappConnector: created pooled HTTP session (lazy)")
            return self._session

    async def _close_session(self) -> None:
        """Close the pooled HTTP session cleanly."""
        async with self._session_lock:
            if self._session is not None and not self._session.closed:
                await self._session.close()
                log.debug("WhatsappConnector: closed pooled HTTP session")
            self._session = None

    def security_warnings(self) -> list[dict]:
        warnings = []
        if self.app_secret is None:
            warnings.append({"code": "webhook_signature_unverified",
                             "message": UNSIGNED_WEBHOOK_WARNING})
        if self.ssl is False:
            warnings.append({"code": "tls_unverified",
                             "message": UNVERIFIED_TLS_WARNING})
        return warnings
        
        
        
    def __build_routes(self, endpoint_prefix: str):
        assert endpoint_prefix is not None, "Endpoint prefix not provided"
        
        def shutdown():
            log.warning("Shutting down whatsapp connector")
        
        def startup():
            log.debug(f"Starting up whatsapp connector")

        router = APIRouter(prefix=endpoint_prefix,
                            on_startup=[startup],
                            on_shutdown=[shutdown])

        # Define the routes
        # ---------------------------------------------------------------
        @router.get("/")
        async def verify_endpoint(r: Request):
            token = r.query_params.get("hub.verify_token")
            if token is not None and hmac.compare_digest(token.encode("utf-8"),
                                                         self.verify_token.encode("utf-8")):
                log.info("Verified webhook")
                challenge = r.query_params.get("hub.challenge")
                await self.verification_handler(challenge)
                return int(challenge)
            log.error("Webhook Verification failed")
            await self.verification_handler(False)
            return JSONResponse(status_code=403, content={"success": False})

        def get_display_phone_number(data: dict) -> str:
            """Safely retrieve the display phone number from the incoming data."""
            try:
                return data["entry"][0]["changes"][0]["value"]["metadata"]["display_phone_number"]
            except (IndexError, KeyError, TypeError) as e:
                log.error(f"Error retrieving display phone number: {e}")
                return None

        @router.post("/")
        async def hook(r: Request, background_tasks: BackgroundTasks):
            # Meta signs the exact raw bytes, so verify before parsing. The
            # rejection must stay outside the try below, which answers 200.
            raw_body = await r.body()
            if self.app_secret is not None:
                verified = verify_signature(self.app_secret, raw_body, r.headers.get(SIGNATURE_HEADER))
                if verified is None:
                    log.warning(f"Rejected Whatsapp webhook: missing or malformed {SIGNATURE_HEADER} header")
                    return JSONResponse(status_code=401, content={"detail": "Invalid signature"})
                if not verified:
                    log.warning(f"Rejected Whatsapp webhook: {SIGNATURE_HEADER} does not match")
                    return JSONResponse(status_code=403, content={"detail": "Invalid signature"})
            try:
                # Handle Webhook Subscriptions
                log.info("Received message from Whatsapp")
                data = json.loads(raw_body)
                log.debug(json.dumps(data, indent=2))

                # SCL-02: Deduplicate by wamid before processing
                wamid = extract_wamid(data)
                if wamid:
                    is_dup = await self.deduplicator.is_duplicate(wamid)
                    if is_dup:
                        log.debug(f"Dropped duplicate webhook for wamid {wamid[:20]}...")
                        return {"success": True}

                display_phone_number = get_display_phone_number(data)
                if self.allowed_numbers and display_phone_number not in self.allowed_numbers:
                    log.warning(f"Display phone number {display_phone_number} is not allowed.")
                    return {"success": True}
                else:
                    # SCL-02: Use pluggable dispatcher or fallback to BackgroundTasks
                    if self.dispatcher is not None:
                        await self.dispatcher.dispatch(self.__process_message, data)
                    else:
                        background_tasks.add_task(self.__process_message, data)
                    return {"success": True}
            except Exception as e:
                # Avoid replaying the message
                log.error(f"Error processing message: {e}")
                return {"success": True}
        # ---------------------------------------------------------------
        return router
    
    async def __process_message(self, data: dict):      
        changed_field = self.changed_field(data)
        log.debug(f"Changed field: {changed_field}")
        if changed_field == "messages":
            if self.is_reaction(data):
                log.debug("Reaction received")
                return
            new_message = self.is_message(data)
            log.debug(f"New message: {new_message}")
            if new_message:
                session = await self._get_session()
                msg = await WhatsappMessage.load_from_message(
                    data=data, 
                    token=self.token, 
                    phone_number_id=self.phone_number_id, 
                    connector=self,
                    session=session,
                )
                if msg.id:
                    await self.__mark_as_read(msg.id)
                else:
                    log.debug("Incoming WhatsApp message has no wamid; skipping read receipt and typing indicator")
                if self.gateway:
                    typing_task = self._start_typing_refresh(msg.id)
                    try:
                        async for m in self.gateway.process_message(msg, mode=self.stream_mode):
                            pass
                    finally:
                        await self._stop_typing_refresh(typing_task)

    def on_verification(self, handler: callable):
        """
        Set the handler for verification
        Args:
            handler[function]: The handler function
        """
        assert callable(handler), "Handler must be a function"
        self.verification_handler = handler

    def name(self) -> str:
        """ This method returns the name of the connector. This is used to identify the connector
        In order to allow multiple connectors of the same type to be used in the same application 
        this method must return a unique name for the connector. 
        A good practice is to return the name and a hash of the token.
        """
        h = hash_token(self.phone_number_id)
        return f"whatsapp:{h}"
    
    def set_gateway(self, gateway):
        from cel.gateway.message_gateway import MessageGateway
        assert isinstance(gateway, MessageGateway), \
            "gateway must be an instance of MessageGateway"
        self.gateway = gateway

    def get_router(self) -> APIRouter:
        return self.__build_routes(self.endpoint_prefix)

    async def _start_dispatcher(self) -> None:
        """Start the dispatcher if it supports lifecycle management."""
        if self.dispatcher is not None and hasattr(self.dispatcher, 'start'):
            if isinstance(self.dispatcher, RedisStreamDispatcher):
                self.dispatcher.set_handler(self.__process_message)
            await self.dispatcher.start()

    async def _stop_dispatcher(self) -> None:
        """Stop the dispatcher if it supports lifecycle management."""
        if self.dispatcher is not None and hasattr(self.dispatcher, 'stop'):
            await self.dispatcher.stop()

    async def _close_deduplicator(self) -> None:
        """Close the deduplicator if it supports cleanup."""
        if self.deduplicator is not None and hasattr(self.deduplicator, 'close'):
            await self.deduplicator.close()

    async def _create_session(self) -> None:
        """Create the pooled HTTP session proactively in startup."""
        async with self._session_lock:
            if self._session is None or self._session.closed:
                connector = aiohttp.TCPConnector(ssl=self.ssl)
                self._session = aiohttp.ClientSession(
                    connector=connector,
                    timeout=DEFAULT_SESSION_TIMEOUT
                )
                log.debug("WhatsappConnector: created pooled HTTP session in startup")

    def startup(self, context: MessageGatewayContext):
        log.warning(f"Be sure to setup in Meta Whatsapp Cloud API -> Webhoook this URL: {context.webhook_url}{self.endpoint_prefix}")
        for warning in self.security_warnings():
            log.warning(warning["message"])
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self._create_session())
            loop.create_task(self._start_dispatcher())
        except RuntimeError:
            asyncio.run(self._create_session())
            asyncio.run(self._start_dispatcher())

    async def shutdown(self, context: MessageGatewayContext):
        """Shut down the connector, awaiting all cleanup tasks.

        Stops the dispatcher (which cancels in-flight turn tasks so session
        locks are released immediately), closes the deduplicator, and closes
        the pooled HTTP session.
        """
        log.info("WhatsappConnector shutdown: stopping dispatcher")
        await self._stop_dispatcher()
        log.info("WhatsappConnector shutdown: closing deduplicator")
        await self._close_deduplicator()
        log.info("WhatsappConnector shutdown: closing HTTP session")
        await self._close_session()
        log.info("WhatsappConnector shutdown: complete")

    async def __mark_as_read(self, message_id: str) -> bool:
        """Mark a message as read, showing the typing indicator when it is enabled."""
        assert message_id is not None, "Message ID not provided"
        if self.enable_typing_indicator:
            return await self.send_typing_indicator(message_id)
        return await self._post_read_status(message_id, typing_indicator=False)

    async def send_typing_indicator(self, message_id: str) -> bool:
        """Show the typing indicator in the chat of an incoming message.

        The Cloud API ties the indicator to the incoming message, so this also
        marks it as read. Meta hides the indicator when a reply is sent or after
        ~25 seconds. Best effort: failures are logged, never raised.

        Args:
            - message_id[str]: wamid of the incoming message

        Returns:
            True when the Cloud API accepted the request.
        """
        if not message_id:
            log.debug("Skipping WhatsApp typing indicator: no message_id")
            return False
        return await self._post_read_status(message_id, typing_indicator=True)

    async def _post_read_status(self, message_id: str, typing_indicator: bool) -> bool:
        payload = {
            "messaging_product": "whatsapp",
            "status": "read",
            "message_id": message_id,
        }
        if typing_indicator:
            payload["typing_indicator"] = {"type": "text"}
        action = "typing indicator" if typing_indicator else "read receipt"
        try:
            session = await self._get_session()
            async with session.post(self.url,
                                    headers=build_headers(self.token),
                                    json=payload,
                                    timeout=READ_STATUS_TIMEOUT) as response:
                if response.status == 200:
                    log.debug(f"WhatsApp {action} sent")
                    return True
                log.warning(f"WhatsApp {action} rejected by Cloud API: HTTP {response.status}")
                return False
        except Exception as e:
            # Only the exception type: messages can carry request details.
            log.warning(f"WhatsApp {action} failed: {type(e).__name__}")
            return False

    def _start_typing_refresh(self, message_id: str | None) -> asyncio.Task | None:
        if not (self.enable_typing_indicator and message_id):
            return None
        return asyncio.create_task(self._typing_refresh_loop(message_id))

    async def _typing_refresh_loop(self, message_id: str) -> None:
        while True:
            await asyncio.sleep(self.typing_refresh_interval)
            await self.send_typing_indicator(message_id)

    @staticmethod
    async def _stop_typing_refresh(task: asyncio.Task | None) -> None:
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            # Swallow only the refresh task's own cancellation, not one aimed at the caller.
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise


    async def send_text_message(self, 
                                lead: WhatsappLead, 
                                text: str, 
                                metadata: dict = {}, 
                                is_partial: bool = True,
                                reply_to: str = None):
        """ Send a text message to the lead. The simplest way to send a message to the lead.
        
        Args:
            - lead[WhatsappLead]: The lead to send the message
            - text[str]: The text to send
            - metadata[dict]: Metadata to send with the message
            - is_partial[bool]: If the message is partial or not
            - reply_to[str]: wamid of the message to quote

        Texts longer than the Cloud API limit (4096 characters) are split with
        `split_whatsapp_text` and sent as consecutive messages; only the first
        one quotes `reply_to`. If a part fails, the remaining parts are not sent.
        """
        
        assert isinstance(lead, WhatsappLead), "lead must be instance of WhatsappLead"
        
        dest_label = lead.phone or lead.user_id
        chunks = split_whatsapp_text(text, max_length=TEXT_BODY_LIMIT) if len(text) > TEXT_BODY_LIMIT else [text]
        session = await self._get_session()
        for index, chunk in enumerate(chunks):
            data = {
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "type": "text",
                "text": {
                    "preview_url": False, 
                    "body": chunk
                },
                **lead.destination_fields(),
                **_context_fields(reply_to if index == 0 else None),
            }
            part = f" (part {index + 1}/{len(chunks)})" if len(chunks) > 1 else ""
            log.info(f"Sending message to {dest_label}{part}")
            async with session.post(f"{self.url}", headers=build_headers(self.token), json=data) as r:
                if r.status == 200:
                    log.info(f"Message sent to {dest_label}{part}")
                else:
                    log.error(await r.json())
                    if len(chunks) > 1:
                        log.error(f"Stopped sending long message to {dest_label} after part {index + 1}/{len(chunks)}")
                    return

    async def send_select_message(self, 
                                  lead: WhatsappLead, 
                                  text: str,
                                  options: list[str],
                                  header: str = None,
                                  footer: str = None,
                                  button_text: str = None,
                                  list_title: str = None,
                                  metadata: dict = {}, 
                                  is_partial: bool = True,
                                  reply_to: str = None):
        """ Send a select message to the lead. This will send a message with a list of options
        to the lead. The lead will be able to select one of the options.
        
        Args:
            - lead[WhatsappLead]: The lead to send the message
            - text[str]: The text to send with the options
            - options[list[str | dict]]: Titles, or dicts with `title` and optional `description`
            - header[str]: Text header (lists only accept text headers)
            - footer[str]: Footer text
            - metadata[dict]: Metadata to send with the message
            - is_partial[bool]: If the message is partial or not
            - reply_to[str]: wamid of the message to quote
        """        
        assert isinstance(lead, WhatsappLead), "lead must be instance of WhatsappLead"
        assert options is not None, "Options not provided"
        assert len(options) > 0, "Options must be a list of strings"
        
        rows = [opt if isinstance(opt, dict) else {"title": opt} for opt in options]
        
        if len(rows) > LIST_MAX_ROWS:
            log.critical(f"The maximum number of options is {LIST_MAX_ROWS}. Got: {options}")
            rows = rows[:LIST_MAX_ROWS]
        
        # Row ids are the position, not the title: titles get shortened and
        # two shortened titles could collide.
        items = [
            ListItem(
                id=str(index + 1),
                title=row["title"][:LIST_ROW_TITLE_LIMIT],
                description=(row.get("description") or "")[:LIST_ROW_DESCRIPTION_LIMIT] or None,
            )
            for index, row in enumerate(rows)
        ]
        
        section = {"rows": [json.loads(str(item)) for item in items]}
        if list_title:
            section["title"] = list_title[:SECTION_TITLE_LIMIT]
        
        response = await self._send_select(
            destination={**lead.destination_fields(), **_context_fields(reply_to)},
            list=_drop_none({
                "type": "list",
                "header": _text_header(header),
                "body": {"text": text} if text else None,
                "footer": _footer(footer),
                "action": {
                    "sections": [section],
                    "button": button_text                    
                },
            })
        )
        log.debug(f"Select message response: {response}")
    
    
    async def send_buttons_message(self, 
                                  lead: WhatsappLead, 
                                  text: str,
                                  options: list[str],
                                  header: str = None,
                                  footer: str = None,
                                  metadata: dict = {}, 
                                  is_partial: bool = True,
                                  header_image_url: str = None,
                                  reply_to: str = None):
        """ Send a message with buttons. This will send a message with a limited number of options
        to the lead. The lead will be able to select one of the options.
        For WhatsApp, the maximum number of buttons is 3. And the message is a interactive message with
        reply buttons.
        
        Args:
            - lead[WhatsappLead]: The lead to send the message
            - text[str]: The text to send with the options
            - options[list[str]]: A list of options to send to the lead
            - header[str]: Text header, ignored when header_image_url is set
            - footer[str]: Footer text
            - metadata[dict]: Metadata to send with the message
            - is_partial[bool]: If the message is partial or not
            - header_image_url[str]: Public image URL for the header
            - reply_to[str]: wamid of the message to quote
        """        
        assert isinstance(lead, WhatsappLead), "lead must be instance of WhatsappLead"
        assert options is not None, "Options not provided"
        assert len(options) > 0, "Options must be a list of strings"
        
        options = [opt[:REPLY_BUTTON_TITLE_LIMIT] for opt in options]
        
        if len(options) > 3:
            log.critical(f"The maximum number of options is 3. Got: {options}")
            # trim options to 3
            options = options[:3]
        
        buttons = [ReplyButton(title=opt) for opt in options]
        
        response = await self._send_reply_button(
            destination={**lead.destination_fields(), **_context_fields(reply_to)},
            button=_drop_none({
                "type": "button",
                "header": _media_header(header, header_image_url),
                "body": {"text": text} if text else None,
                "footer": _footer(footer),
                "action": {
                    "buttons": [json.loads(str(button)) for button in buttons]
                }
            })
        )
        log.debug(f"Select message response: {response}")    
    
    async def send_link_message(self, 
                                lead: WhatsappLead, 
                                text: str, 
                                links: list, 
                                metadata: dict = {}, 
                                is_partial: bool = True,
                                header: str = None,
                                header_image_url: str = None,
                                footer: str = None,
                                reply_to: str = None):
        """ Send a link message to the lead. When you need to send a link to some platforms
        like WhatsApp, the platform will automatically generate a preview of the link and embed a link
        to the text in a normal message.
        This method will help you to send a link message most effectively, hidden the preview and 
        embeding the link into a button. This will bring a better user experience.
        
        Args:
        
            - lead[WhatsappLead]: The lead to send the message
            - text[str]: The text to send with the link
            - links[list]: A list of dictionaries containing the link data. 
            Each dictionary must have a `text` and `url` key.
            - metadata[dict]: Metadata to send with the message
            - is_partial[bool]: If the message is partial or not
            - header[str]: Text header, ignored when header_image_url is set
            - header_image_url[str]: Public image URL for the header
            - footer[str]: Footer text
            - reply_to[str]: wamid of the message to quote
    
        Example:
            
            ```python
            links = [
                {"text": "Go to Google", "url": "https://www.google.com"},
                {"text": "Go to Facebook", "url": "https://www.facebook.com"}
            ]
            await conn.send_link_message(ctx.lead, text="Please follow this link", links=links)
            ```
    
        """
        assert isinstance(lead, WhatsappLead), "lead must be instance of WhatsappLead"
        assert links is not None, "Links not provided"
        assert len(links) > 0, "Links must be a list of dictionaries"
        assert text is not None, "Text not provided"
        
        dest_label = lead.phone or lead.user_id
        log.debug(f"Sending Link Message to {dest_label}, text: {text}, url: {links}")
        response = await self._send_link(
            link_label=links[0].get("text"),
            link=links[0].get("url"),
            body=text,
            destination={**lead.destination_fields(), **_context_fields(reply_to)},
            footer=footer,
            header=header,
            image_url=header_image_url,
        )
         
    async def send_typing_action(self, lead):
        """No-op. The Cloud API typing indicator needs the wamid of an incoming
        message, which a lead does not carry. The connector already shows and
        refreshes it while a message is processed (see enable_typing_indicator);
        call send_typing_indicator(message_id) to show it explicitly.

        Args:
            - lead[WhatsappLead]: The lead to send the typing action
        """
        assert isinstance(lead, WhatsappLead), "lead must be instance of WhatsappLead"
    
    
    async def send_message(self, message: OutgoingMessage):
        assert isinstance(message, OutgoingMessage),\
            "message must be an instance of OutgoingMessage"
        assert isinstance(message.lead, WhatsappLead),\
            "lead must be an instance of TelegramLead"
        lead = message.lead
        
        reply_to = getattr(message, "reply_to", None)

        if message.type == OutgoingMessageType.TEXT:
            assert isinstance(message, OutgoingTextMessage),\
            "message must be an instance of OutgoingMessage"
            # Only pass reply_to when set: subclasses may override
            # send_text_message with the older signature.
            await self.send_text_message(lead, 
                                         message.content, 
                                         metadata=message.metadata, 
                                         is_partial=message.is_partial,
                                         **({"reply_to": reply_to} if reply_to else {}))
            
        if message.type == OutgoingMessageType.SELECT:
            assert isinstance(message, OutgoingSelectMessage),\
            "message must be an instance of OutgoingSelectMessage"
            
            await self.send_select_message(lead, 
                                           message.content, 
                                           options=message.rows, 
                                           header=message.header,
                                           footer=message.footer,
                                           metadata=message.metadata, 
                                           button_text=message.button,
                                           list_title=message.list_title,
                                           is_partial=message.is_partial,
                                           reply_to=reply_to)
            
        if message.type == OutgoingMessageType.BUTTONS:
            assert isinstance(message, OutgoingButtonsMessage),\
            "message must be an instance of OutgoingSelectMessage"
            
            await self.send_buttons_message(lead, 
                                           message.content, 
                                           options=message.options, 
                                           header=message.header,
                                           footer=message.footer,
                                           metadata=message.metadata, 
                                           is_partial=message.is_partial,
                                           header_image_url=message.header_image_url,
                                           reply_to=reply_to)            
        
        if message.type == OutgoingMessageType.LINK:
            assert isinstance(message, OutgoingLinkMessage),\
            "message must be an instance of OutgoingLinkMessage"
            
            await self.send_link_message(lead, 
                                         message.content, 
                                         links=message.links, 
                                         metadata=message.metadata, 
                                         is_partial=message.is_partial,
                                         header=message.header,
                                         header_image_url=message.header_image_url,
                                         footer=message.footer,
                                         reply_to=reply_to)

    async def send_reaction(self, lead: WhatsappLead, message_id: str, emoji: str):
        """Reacts with an emoji to a message the lead sent.

        WhatsApp only accepts reactions to messages received from the user,
        up to 30 days old. Delivery failures arrive later as a webhook with
        error 131009.

        Args:
            - lead[WhatsappLead]: The lead who sent the message
            - message_id[str]: wamid of the message to react to
            - emoji[str]: The emoji
        """
        assert isinstance(lead, WhatsappLead), "lead must be instance of WhatsappLead"
        assert isinstance(message_id, str) and message_id, "message_id must be a non-empty string"
        assert isinstance(emoji, str), "emoji must be a string"

        dest_label = lead.phone or lead.user_id
        data = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "type": "reaction",
            "reaction": {"message_id": message_id, "emoji": emoji},
            **lead.destination_fields(),
        }
        session = await self._get_session()
        async with session.post(f"{self.url}", headers=build_headers(self.token), json=data) as r:
            if r.status == 200:
                log.debug(f"Reaction {emoji!r} sent to {dest_label}")
            else:
                log.error(await r.json())


    async def _send_link(self, 
                         link_label: str, 
                         body: str | None,
                         link: str,
                         destination: dict,
                         footer: str | None = None,
                         image_url: str = None,
                         header: str | None = None) -> None:
        await self._send_cta_url(
            destination=destination,
            cta_url=_drop_none({
                "type": "cta_url",
                "header": _media_header(header, image_url),
                "body": {
                    "text": body
                },
                "footer": _footer(footer),
                "action": {
                    "name": "cta_url",
                    "parameters": {
                        "display_text": link_label,
                        "url": link
                    }
                }                
            })
        )

    def _create_button(self, button: Dict[Any, Any]) -> Dict[Any, Any]:
        """
        Method to create a button object to be used in the send_message method.

        Args:
                button[dict]: A dictionary containing the button data
        """
        data = {"type": "list", "action": button.get("action")}
        if button.get("header"):
            data["header"] = {"type": "text", "text": button.get("header")}
        if button.get("body"):
            data["body"] = {"text": button.get("body")}
        if button.get("footer"):
            data["footer"] = {"text": button.get("footer")}
        return data

    async def _send_button(self, button: Dict[Any, Any], destination: dict) -> Dict[Any, Any]:
        """
        Sends an interactive buttons message to a WhatsApp user

        Args:
            button[dict]: A dictionary containing the button data(rows-title may not exceed 20 characters)
            destination[dict]: Cloud API destination (`to` and/or `recipient`)

        check https://github.com/Neurotech-HQ/whatsapp#sending-interactive-reply-buttons for an example.
        """
        assert isinstance(destination, dict) and destination, "Destination must be a non-empty dictionary"
        assert isinstance(button, dict), "Button must be a dictionary"
        
        dest_label = destination.get("to") or destination.get("recipient")
        data = {
            "messaging_product": "whatsapp",
            "type": "interactive",
            "interactive": self._create_button(button),
            **destination,
        }
        
        log.debug(f"Sending buttons to {dest_label}")
        headers = build_headers(self.token)
        session = await self._get_session()
        async with session.post(f"{self.url}", headers=headers, json=data) as r:
            if r.status == 200:
                log.debug(f"Message sent to {dest_label}")
            else:
                log.error(await r.json())     
                    
    async def _send_select(
        self, 
        list: Dict[Any, Any], 
        destination: dict
    ) -> Dict[Any, Any]:
        """
        Sends an interactive list message to a WhatsApp user

        Args:
            button[dict]: A dictionary containing the button data
            destination[dict]: Cloud API destination (`to` and/or `recipient`)

        Note:
            The maximum number of buttons is 3, more than 3 buttons will rise an error.
        """
        dest_label = destination.get("to") or destination.get("recipient")
        data = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "type": "interactive",
            "interactive": list,
            **destination,
        }
        headers = build_headers(self.token)
        session = await self._get_session()
        async with session.post(f"{self.url}", headers=headers, json=data) as r:
            if r.status == 200:
                log.debug(f"Message sent to {dest_label}")
            else:
                log.error(await r.json())

    async def _send_reply_button(
        self, 
        button: Dict[Any, Any], 
        destination: dict
    ) -> Dict[Any, Any]:
        """
        Sends an interactive reply buttons[menu] message to a WhatsApp user

        Args:
            button[dict]: A dictionary containing the button data
            destination[dict]: Cloud API destination (`to` and/or `recipient`)

        Note:
            The maximum number of buttons is 3, more than 3 buttons will rise an error.
        """
        if len(button["action"]["buttons"]) > 3:
            raise ValueError("The maximum number of buttons is 3.")
        
        dest_label = destination.get("to") or destination.get("recipient")
        data = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "type": "interactive",
            "interactive": button,
            **destination,
        }
        headers = build_headers(self.token)
        session = await self._get_session()
        async with session.post(f"{self.url}", headers=headers, json=data) as r:
            if r.status == 200:
                log.debug(f"Message sent to {dest_label}")
            else:
                log.error(await r.json())

    async def _send_cta_url(
        self, cta_url: Dict[Any, Any], 
        destination: dict
    ) -> Dict[Any, Any]:
        """
        Sends a call to action url message to a WhatsApp user

        Args:
            cta_url[dict]: A dictionary containing the cta url data
            destination[dict]: Cloud API destination (`to` and/or `recipient`)

        check
        
        """
        dest_label = destination.get("to") or destination.get("recipient")
        data = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "type": "interactive",
            "interactive": cta_url,
            **destination,
        }
        headers = build_headers(self.token)
        session = await self._get_session()
        async with session.post(f"{self.url}", headers=headers, json=data) as r:
            if r.status == 200:
                log.debug(f"Message sent to {dest_label}")
            else:
                log.error(await r.json())

    async def send_document_message(self, lead, content: str | bytes | BinaryIO, 
                                    filename:str, caption:str = None, metadata: dict = {}, is_partial: bool = True):
        dest_label = lead.phone or lead.user_id
        log.debug(f"Sending document {filename} (caption:{caption}) message to {dest_label}")
        
        assert isinstance(lead, WhatsappLead), "lead must be instance of WhatsappLead"
        assert isinstance(filename, str), "filename must be a string"
        if not dest_label:
            raise ValueError("WhatsappLead has neither phone nor user_id")
        if not lead.phone and lead.user_id:
            log.warning(
                "Sending document using BSUID; pywa `to` may not accept recipient. "
                f"user_id={lead.user_id}"
            )
        
        from pywa import WhatsApp
        
        # get mimet type from filename
        import mimetypes
        mime_type, _ = mimetypes.guess_type(filename)
        log.debug(f"Mime type: {mime_type}")

        pywa_options = {}
        if self.base_url != BASE_URL:
            import httpx
            pywa_options["session"] = httpx.Client()

        wa = WhatsApp(
            phone_id=self.phone_number_id,
            token=self.token,
            **pywa_options
        )
        if "session" in pywa_options:
            # pywa always points its session at graph.facebook.com
            pywa_options["session"].base_url = self.base_url

        # Send the document
        wa.send_document(
            to=dest_label,
            document=content,
            filename=filename,
            caption=caption,
            mime_type=mime_type,
            footer=caption
        )



    # all the files starting with _ are imported here, and should not be imported directly.
    changed_field = staticmethod(changed_field)
    is_message = staticmethod(is_message)
    is_reaction = staticmethod(is_reaction)
