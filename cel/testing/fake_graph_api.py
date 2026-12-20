"""Local fake of the Meta Graph API endpoints WhatsappConnector calls.

Point ``WhatsappConnector(base_url=fake.base_url)`` at it and every outbound
send, read receipt, media lookup, media download and media upload stays on
127.0.0.1. Each request is recorded as a :class:`GraphCall`, and faults
(4xx/429/5xx or latency) can be injected per route.
"""
from __future__ import annotations

import asyncio
import base64
import email
import email.policy
import hashlib
import json
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Iterable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from cel.connectors.whatsapp.constants import GRAPH_API_VERSION
from cel.testing.envelope import MetaEnvelopeBuilder, StatusType
from cel.testing.server import ThreadedASGIServer

if TYPE_CHECKING:
    from cel.testing.driver import WebhookDriver, WebhookResult

__all__ = [
    "ANY_ROUTE",
    "FakeGraphAPI",
    "Fault",
    "GraphCall",
    "MediaFixture",
    "ROUTE_MEDIA_DELETE",
    "ROUTE_MEDIA_DOWNLOAD",
    "ROUTE_MEDIA_INFO",
    "ROUTE_MEDIA_UPLOAD",
    "ROUTE_MESSAGES",
    "graph_error",
]

ROUTE_MESSAGES = "messages"
ROUTE_MEDIA_UPLOAD = "media_upload"
ROUTE_MEDIA_INFO = "media_info"
ROUTE_MEDIA_DOWNLOAD = "media_download"
ROUTE_MEDIA_DELETE = "media_delete"
ANY_ROUTE = "*"

_MESSAGE_TYPES = {"text", "image", "audio", "video", "document", "sticker", "location",
                  "contacts", "interactive", "template", "reaction"}
_MEDIA_TYPES = {"image", "audio", "video", "document", "sticker"}

_ERRORS = {
    400: (100, "Invalid parameter"),
    401: (190, "Invalid OAuth access token"),
    403: (200, "Requires permission"),
    404: (100, "Unsupported request: object does not exist"),
    429: (130429, "Rate limit hit"),
    500: (131000, "Something went wrong"),
    503: (131016, "Service unavailable"),
}


def graph_error(status: int, message: str | None = None, code: int | None = None) -> dict[str, Any]:
    """A Graph API error body shaped like Meta's."""
    default_code, default_message = _ERRORS.get(status, (131000, "Something went wrong"))
    code = default_code if code is None else code
    return {
        "error": {
            "message": f"(#{code}) {message or default_message}",
            "type": "OAuthException",
            "code": code,
            "fbtrace_id": "FAKE" + secrets.token_hex(8),
        }
    }


@dataclass
class GraphCall:
    """One request received by the fake, with the answer it got."""
    route: str
    method: str
    path: str
    version: str | None
    phone_number_id: str | None
    media_id: str | None
    headers: dict[str, str]
    payload: Any
    status_code: int
    response: Any
    error: str | None = None
    fault: "Fault | None" = None
    timestamp: float = field(default_factory=time.time)

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300

    @property
    def authorization(self) -> str | None:
        return self.headers.get("authorization")

    @property
    def is_read_receipt(self) -> bool:
        return (self.route == ROUTE_MESSAGES and isinstance(self.payload, dict)
                and self.payload.get("status") == "read")

    @property
    def kind(self) -> str | None:
        """``mark_as_read`` for read receipts, else the Cloud API message ``type``."""
        if self.route != ROUTE_MESSAGES or not isinstance(self.payload, dict):
            return None
        if self.is_read_receipt:
            return "mark_as_read"
        return self.payload.get("type", "text")

    @property
    def interactive_type(self) -> str | None:
        if self.kind != "interactive":
            return None
        return (self.payload.get("interactive") or {}).get("type")

    @property
    def recipient(self) -> str | None:
        if not isinstance(self.payload, dict):
            return None
        return self.payload.get("to") or self.payload.get("recipient")

    @property
    def text(self) -> str | None:
        if self.kind != "text":
            return None
        return (self.payload.get("text") or {}).get("body")

    @property
    def wamid(self) -> str | None:
        """The ``wamid`` the fake assigned to an accepted outbound message."""
        if isinstance(self.response, dict):
            messages = self.response.get("messages") or []
            if messages:
                return messages[0].get("id")
        return None


@dataclass
class MediaFixture:
    """In-memory media served by ``GET /{version}/{media_id}`` and the download URL."""
    media_id: str
    content: bytes
    mime_type: str
    filename: str | None = None

    @property
    def file_size(self) -> int:
        return len(self.content)

    @property
    def sha256_hex(self) -> str:
        return hashlib.sha256(self.content).hexdigest()

    @property
    def sha256_b64(self) -> str:
        """The digest format Meta puts in inbound webhook media objects."""
        return base64.b64encode(hashlib.sha256(self.content).digest()).decode("ascii")


@dataclass
class Fault:
    """Fault rule applied to requests on ``route`` (or every route with ``"*"``).

    The first ``skip`` matching requests pass, then the next ``times`` requests
    (forever when None) wait ``delay`` seconds and, when ``status`` is set,
    are answered with that status and ``body`` (a Meta error by default).
    """
    route: str = ROUTE_MESSAGES
    status: int | None = 500
    body: Any = None
    delay: float = 0.0
    times: int | None = 1
    skip: int = 0
    seen: int = 0
    fired: int = 0

    @property
    def exhausted(self) -> bool:
        return self.times is not None and self.fired >= self.times

    def _claim(self, route: str) -> bool:
        if self.route not in (ANY_ROUTE, route) or self.exhausted:
            return False
        self.seen += 1
        if self.seen <= self.skip:
            return False
        self.fired += 1
        return True


def _parse_multipart(content_type: str, body: bytes) -> dict[str, dict[str, Any]]:
    head = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1")
    message = email.message_from_bytes(head + body, policy=email.policy.HTTP)
    fields: dict[str, dict[str, Any]] = {}
    if not message.is_multipart():
        return fields
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if not name:
            continue
        fields[name] = {
            "filename": part.get_filename(),
            "content_type": part.get("Content-Type") and part.get_content_type(),
            "content": part.get_payload(decode=True) or b"",
        }
    return fields


def _validate_message(payload: Any) -> str | None:
    """Returns why a ``/messages`` payload would be rejected, or None."""
    if not isinstance(payload, dict):
        return "Body must be a JSON object"
    if payload.get("messaging_product") != "whatsapp":
        return "messaging_product must be 'whatsapp'"
    if payload.get("status") == "read":
        return None if payload.get("message_id") else "message_id is required to mark as read"
    if not (payload.get("to") or payload.get("recipient")):
        return "'to' or 'recipient' is required"
    msg_type = payload.get("type", "text")
    if msg_type not in _MESSAGE_TYPES:
        return f"Unsupported message type: {msg_type}"
    return _validate_content(msg_type, payload.get(msg_type))


def _validate_content(msg_type: str, content: Any) -> str | None:
    if msg_type == "contacts":
        return None if isinstance(content, list) and content else "contacts must be a non-empty list"
    if not isinstance(content, dict):
        return f"'{msg_type}' object is required"
    if msg_type == "text" and not content.get("body"):
        return "text.body is required"
    if msg_type in _MEDIA_TYPES and not (content.get("id") or content.get("link")):
        return f"{msg_type}.id or {msg_type}.link is required"
    if msg_type == "reaction" and not content.get("message_id"):
        return "reaction.message_id is required"
    if msg_type == "interactive":
        return _validate_interactive(content)
    return None


def _validate_interactive(interactive: dict[str, Any]) -> str | None:
    kind = interactive.get("type")
    action = interactive.get("action")
    if not kind:
        return "interactive.type is required"
    if not isinstance(action, dict):
        return "interactive.action is required"
    if kind == "button":
        buttons = action.get("buttons") or []
        if not 1 <= len(buttons) <= 3:
            return "interactive button messages need 1 to 3 buttons"
    elif kind == "list":
        sections = action.get("sections") or []
        if not sections or not all(s.get("rows") for s in sections):
            return "interactive list messages need sections with rows"
        if not action.get("button"):
            return "interactive.action.button is required for lists"
    elif kind == "cta_url":
        parameters = action.get("parameters") or {}
        if not (parameters.get("url") and parameters.get("display_text")):
            return "cta_url needs action.parameters.url and display_text"
    return None


@dataclass
class _Reply:
    status: int
    body: Any = None
    error: str | None = None
    raw: bytes | None = None
    media_type: str | None = None

    @classmethod
    def fail(cls, status: int, error: str, body: Any) -> "_Reply":
        return cls(status, body, error=error)

    def to_response(self) -> Response:
        if self.raw is not None:
            return Response(content=self.raw, status_code=self.status, media_type=self.media_type)
        return JSONResponse(status_code=self.status, content=self.body)


async def _fault_reply(fault: Fault) -> _Reply | None:
    if fault.delay:
        await asyncio.sleep(fault.delay)
    if fault.status is None:
        return None
    body = fault.body if fault.body is not None else graph_error(fault.status)
    return _Reply.fail(fault.status, "injected fault", body)


def _parse_payload(route: str, content_type: str, body: bytes) -> Any:
    if route == ROUTE_MEDIA_UPLOAD:
        return _parse_multipart(content_type, body)
    if route != ROUTE_MESSAGES or not body:
        return None
    try:
        return json.loads(body)
    except ValueError:
        return body.decode("utf-8", errors="replace")


class FakeGraphAPI:
    """Offline stand-in for ``https://graph.facebook.com/<version>``.

    Args:
        version: Version segment used in :attr:`base_url`. Requests without a
            version segment are accepted too.
        strict: Reject structurally invalid ``/messages`` payloads with a 400.
        require_auth: Answer 401 when the ``Authorization: Bearer`` header is missing.
        host, port: Bind address; port 0 picks a free port.

    Example::

        with FakeGraphAPI() as graph:
            connector = WhatsappConnector(token="test", phone_number_id="1",
                                          base_url=graph.base_url)
            ...
            assert graph.sent_messages[0].text == "Hello"
    """

    def __init__(self, version: str = GRAPH_API_VERSION, *, strict: bool = True,
                 require_auth: bool = True, host: str = "127.0.0.1", port: int = 0):
        self.version = version
        self.strict = strict
        self.require_auth = require_auth
        self._lock = threading.Lock()
        self._calls: list[GraphCall] = []
        self._faults: list[Fault] = []
        self._media: dict[str, MediaFixture] = {}
        self.app = self._build_app()
        self._server = ThreadedASGIServer(self.app, host=host, port=port)

    # Lifecycle -----------------------------------------------------------

    def start(self) -> "FakeGraphAPI":
        self._server.start()
        return self

    def stop(self) -> None:
        self._server.stop()

    def __enter__(self) -> "FakeGraphAPI":
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.stop()

    async def __aenter__(self) -> "FakeGraphAPI":
        await asyncio.to_thread(self.start)
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await asyncio.to_thread(self.stop)

    @property
    def url(self) -> str:
        """Server root, e.g. ``http://127.0.0.1:54321``."""
        return self._server.url

    @property
    def base_url(self) -> str:
        """Value for ``WhatsappConnector(base_url=...)``."""
        return f"{self.url}/{self.version}"

    # Inspection ----------------------------------------------------------

    @property
    def calls(self) -> list[GraphCall]:
        with self._lock:
            return list(self._calls)

    def calls_for(self, route: str) -> list[GraphCall]:
        return [c for c in self.calls if c.route == route]

    @property
    def message_calls(self) -> list[GraphCall]:
        """Every ``/messages`` request, including rejected ones and read receipts."""
        return self.calls_for(ROUTE_MESSAGES)

    @property
    def sent_messages(self) -> list[GraphCall]:
        """Accepted outbound messages, excluding read receipts."""
        return [c for c in self.message_calls if c.ok and not c.is_read_receipt]

    @property
    def read_receipts(self) -> list[GraphCall]:
        return [c for c in self.message_calls if c.ok and c.is_read_receipt]

    def texts(self) -> list[str]:
        return [c.text for c in self.sent_messages if c.text is not None]

    def reset(self) -> None:
        """Forgets recorded calls and faults. Media fixtures are kept."""
        with self._lock:
            self._calls.clear()
            self._faults.clear()

    def wait_for(self, predicate: Callable[[list[GraphCall]], bool] | int, *,
                 route: str | None = ROUTE_MESSAGES, timeout: float = 5.0) -> list[GraphCall]:
        """Blocks until ``predicate(calls)`` is true, or until ``predicate`` calls
        were recorded when an int is given. Returns the matching calls."""
        deadline = time.monotonic() + timeout
        while True:
            calls, done = self._check(predicate, route)
            if done:
                return calls
            if time.monotonic() > deadline:
                raise TimeoutError(f"Fake Graph API condition not met; calls={calls!r}")
            time.sleep(0.01)

    async def async_wait_for(self, predicate: Callable[[list[GraphCall]], bool] | int, *,
                             route: str | None = ROUTE_MESSAGES, timeout: float = 5.0) -> list[GraphCall]:
        """Async version of :meth:`wait_for`."""
        deadline = time.monotonic() + timeout
        while True:
            calls, done = self._check(predicate, route)
            if done:
                return calls
            if time.monotonic() > deadline:
                raise TimeoutError(f"Fake Graph API condition not met; calls={calls!r}")
            await asyncio.sleep(0.01)

    def _check(self, predicate: Callable[[list[GraphCall]], bool] | int,
               route: str | None) -> tuple[list[GraphCall], bool]:
        calls = self.calls if route is None else self.calls_for(route)
        if isinstance(predicate, int):
            return calls, len(calls) >= predicate
        return calls, bool(predicate(calls))

    # Media fixtures ------------------------------------------------------

    def add_media(self, content: bytes, mime_type: str, *, media_id: str | None = None,
                  filename: str | None = None) -> MediaFixture:
        """Registers media that inbound webhooks can reference by ``media_id``."""
        fixture = MediaFixture(media_id=media_id or self._new_media_id(), content=content,
                               mime_type=mime_type, filename=filename)
        with self._lock:
            self._media[fixture.media_id] = fixture
        return fixture

    @property
    def media(self) -> dict[str, MediaFixture]:
        with self._lock:
            return dict(self._media)

    def media_download_url(self, media_id: str) -> str:
        return f"{self.url}/media-download/{media_id}"

    @staticmethod
    def _new_media_id() -> str:
        return str(10 ** 15 + secrets.randbelow(9 * 10 ** 15))

    # Fault injection -----------------------------------------------------

    def inject_fault(self, route: str = ROUTE_MESSAGES, status: int | None = 500, *,
                     times: int | None = 1, skip: int = 0, body: Any = None,
                     delay: float = 0.0) -> Fault:
        """Adds a fault rule. Rules are checked in the order they were added and
        the first one that claims a request applies to it."""
        fault = Fault(route=route, status=status, body=body, delay=delay, times=times, skip=skip)
        with self._lock:
            self._faults.append(fault)
        return fault

    def inject_latency(self, delay: float, route: str = ANY_ROUTE, *,
                       times: int | None = None, skip: int = 0) -> Fault:
        return self.inject_fault(route, None, times=times, skip=skip, delay=delay)

    def clear_faults(self) -> None:
        with self._lock:
            self._faults.clear()

    def _claim_fault(self, route: str) -> Fault | None:
        with self._lock:
            for fault in self._faults:
                if fault._claim(route):
                    return fault
        return None

    # Status webhooks -----------------------------------------------------

    async def emit_status(self, driver: "WebhookDriver", message_id: str,
                          status: StatusType = "delivered", *, recipient_id: str | None = None,
                          builder: MetaEnvelopeBuilder | None = None,
                          target: int | str | None = None, **kwargs: Any) -> "WebhookResult":
        """Sends a signed ``statuses`` webhook for ``message_id`` through ``driver``."""
        builder = builder or driver.builder
        envelope = builder.status(message_id, status, recipient_id=recipient_id, **kwargs)
        return await driver.send(envelope, target=target)

    async def emit_statuses(self, driver: "WebhookDriver",
                            statuses: Iterable[StatusType] = ("sent", "delivered", "read"), *,
                            calls: Iterable[GraphCall] | None = None,
                            builder: MetaEnvelopeBuilder | None = None) -> list["WebhookResult"]:
        """Emits each status for every accepted outbound message (or ``calls``)."""
        results = []
        statuses = list(statuses)
        for call in (self.sent_messages if calls is None else calls):
            for status in statuses:
                results.append(await self.emit_status(driver, call.wamid, status,
                                                      recipient_id=call.recipient, builder=builder))
        return results

    # HTTP app ------------------------------------------------------------

    def _record(self, call: GraphCall) -> None:
        with self._lock:
            self._calls.append(call)

    async def _handle(self, request: Request, route: str, *, version: str | None = None,
                      phone_number_id: str | None = None, media_id: str | None = None) -> Response:
        payload = _parse_payload(route, request.headers.get("content-type", ""), await request.body())
        fault = self._claim_fault(route)
        reply = await _fault_reply(fault) if fault is not None else None
        if reply is None:
            reply = self._respond(route, payload, media_id, request.headers.get("authorization", ""))
        self._record(GraphCall(route=route, method=request.method, path=request.url.path,
                               version=version, phone_number_id=phone_number_id,
                               media_id=media_id, headers=dict(request.headers),
                               payload=payload, status_code=reply.status, response=reply.body,
                               error=reply.error, fault=fault))
        return reply.to_response()

    def _respond(self, route: str, payload: Any, media_id: str | None, authorization: str) -> "_Reply":
        if self.require_auth and not authorization.startswith("Bearer "):
            return _Reply.fail(401, "missing bearer token", graph_error(401))
        if route == ROUTE_MESSAGES:
            return self._respond_messages(payload)
        if route == ROUTE_MEDIA_UPLOAD:
            return self._respond_upload(payload)
        return self._respond_media(route, media_id)

    def _respond_messages(self, payload: Any) -> "_Reply":
        error = _validate_message(payload) if self.strict else None
        if error:
            return _Reply.fail(400, error, graph_error(400, error))
        if not isinstance(payload, dict):
            payload = {}
        if payload.get("status") == "read":
            return _Reply(200, {"success": True})
        to = payload.get("to") or payload.get("recipient")
        return _Reply(200, {
            "messaging_product": "whatsapp",
            "contacts": [{"input": to, "wa_id": to}],
            "messages": [{"id": "wamid.FAKE" + base64.b64encode(secrets.token_bytes(24)).decode()}],
        })

    def _respond_upload(self, fields: dict[str, dict[str, Any]]) -> "_Reply":
        file_field = fields.get("file")
        if not file_field or not file_field["content"]:
            return _Reply.fail(400, "file is required", graph_error(400, "file is required"))
        declared_type = (fields.get("type") or {}).get("content", b"").decode()
        mime_type = file_field["content_type"] or declared_type or "application/octet-stream"
        fixture = self.add_media(file_field["content"], mime_type, filename=file_field["filename"])
        return _Reply(200, {"id": fixture.media_id})

    def _respond_media(self, route: str, media_id: str | None) -> "_Reply":
        fixture = self.media.get(media_id)
        if fixture is None:
            return _Reply.fail(404, "unknown media", graph_error(404))
        if route == ROUTE_MEDIA_INFO:
            return _Reply(200, {
                "messaging_product": "whatsapp",
                "url": self.media_download_url(fixture.media_id),
                "mime_type": fixture.mime_type,
                "sha256": fixture.sha256_hex,
                "file_size": fixture.file_size,
                "id": fixture.media_id,
            })
        if route == ROUTE_MEDIA_DELETE:
            with self._lock:
                self._media.pop(fixture.media_id, None)
            return _Reply(200, {"success": True})
        return _Reply(200, raw=fixture.content, media_type=fixture.mime_type)

    def _build_app(self) -> FastAPI:
        app = FastAPI(title="Fake Meta Graph API", docs_url=None, redoc_url=None, openapi_url=None)

        # Registration order matters: fixed paths before the catch-all patterns.
        @app.get("/media-download/{media_id}")
        async def media_download(request: Request, media_id: str):
            return await self._handle(request, ROUTE_MEDIA_DOWNLOAD, media_id=media_id)

        @app.post("/{version}/{phone_number_id}/messages")
        async def messages(request: Request, version: str, phone_number_id: str):
            return await self._handle(request, ROUTE_MESSAGES, version=version,
                                      phone_number_id=phone_number_id)

        @app.post("/{phone_number_id}/messages")
        async def messages_unversioned(request: Request, phone_number_id: str):
            return await self._handle(request, ROUTE_MESSAGES, phone_number_id=phone_number_id)

        @app.post("/{version}/{phone_number_id}/media")
        async def media_upload(request: Request, version: str, phone_number_id: str):
            return await self._handle(request, ROUTE_MEDIA_UPLOAD, version=version,
                                      phone_number_id=phone_number_id)

        @app.post("/{phone_number_id}/media")
        async def media_upload_unversioned(request: Request, phone_number_id: str):
            return await self._handle(request, ROUTE_MEDIA_UPLOAD, phone_number_id=phone_number_id)

        @app.get("/{version}/{media_id}")
        async def media_info(request: Request, version: str, media_id: str):
            return await self._handle(request, ROUTE_MEDIA_INFO, version=version, media_id=media_id)

        @app.get("/{media_id}")
        async def media_info_unversioned(request: Request, media_id: str):
            return await self._handle(request, ROUTE_MEDIA_INFO, media_id=media_id)

        @app.delete("/{version}/{media_id}")
        async def media_delete(request: Request, version: str, media_id: str):
            return await self._handle(request, ROUTE_MEDIA_DELETE, version=version, media_id=media_id)

        @app.delete("/{media_id}")
        async def media_delete_unversioned(request: Request, media_id: str):
            return await self._handle(request, ROUTE_MEDIA_DELETE, media_id=media_id)

        return app
