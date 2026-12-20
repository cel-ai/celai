"""Signed HTTP driver for the WhatsappConnector webhook.

Plays Meta's side of the webhook: signs the exact raw body with
``X-Hub-Signature-256`` and POSTs it to one or more targets. A target is a
live base URL (``"http://pod-a:8000"``) or an in-process ASGI app (e.g.
``MessageGateway.app``), so the same scenario runs against a test app or
against several replicas behind real HTTP.
"""
from __future__ import annotations

import asyncio
import enum
import hashlib
import hmac
import itertools
import json
import secrets
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

import httpx

from cel.testing.envelope import MetaEnvelopeBuilder, dumps, envelope_wamid

__all__ = [
    "SIGNATURE_HEADER",
    "SignatureMode",
    "WebhookDriver",
    "WebhookResult",
    "WebhookTarget",
    "sign_body",
]

SIGNATURE_HEADER = "X-Hub-Signature-256"
IN_PROCESS_BASE_URL = "http://testserver"


def sign_body(body: bytes, app_secret: str) -> str:
    """The ``X-Hub-Signature-256`` value Meta would send for ``body``."""
    return "sha256=" + hmac.new(app_secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


class SignatureMode(str, enum.Enum):
    """How the driver signs a webhook.

    VALID          correct signature for the body (needs ``app_secret``)
    MISSING        no signature header (connector answers 401)
    MALFORMED      header present but not ``sha256=<64 hex>`` (connector answers 401)
    WRONG_SECRET   well-formed signature made with another secret (connector answers 403)
    TAMPERED       valid signature of a different body (connector answers 403)
    """
    VALID = "valid"
    MISSING = "missing"
    MALFORMED = "malformed"
    WRONG_SECRET = "wrong_secret"
    TAMPERED = "tampered"


@dataclass
class WebhookTarget:
    """One webhook receiver: a replica of the app under test."""
    name: str
    client: httpx.AsyncClient
    owns_client: bool = True


@dataclass
class WebhookResult:
    """What one webhook delivery returned."""
    target: str
    status_code: int
    body: bytes
    signature: str | None
    wamid: str | None
    response: httpx.Response

    @property
    def json(self) -> Any:
        try:
            return self.response.json()
        except ValueError:
            return None


class WebhookDriver:
    """Sends signed Meta webhooks to WhatsappConnector endpoints.

    Args:
        targets: A base URL, an ASGI app, an ``httpx.AsyncClient``, a list of
            those, or a mapping of name to any of those.
        app_secret: Meta App Secret the connector under test was configured with.
        verify_token: ``hub.verify_token`` used by :meth:`verify`.
        endpoint: Webhook path. WhatsappConnector serves ``<prefix>/``.
        builder: Envelope builder used by :meth:`send_text` and status helpers.
        timeout: Per-request timeout in seconds.

    Without an explicit ``target``, deliveries rotate round-robin over targets.
    """

    def __init__(self,
                 targets: Any,
                 app_secret: str | None = None,
                 *,
                 verify_token: str | None = None,
                 endpoint: str = "/whatsapp/",
                 builder: MetaEnvelopeBuilder | None = None,
                 timeout: float = 10.0):
        self.app_secret = app_secret
        self.verify_token = verify_token
        self.endpoint = endpoint
        self.builder = builder or MetaEnvelopeBuilder()
        self.timeout = timeout
        self.targets = self._build_targets(targets)
        if not self.targets:
            raise ValueError("At least one target is required")
        self._rotation = itertools.cycle(range(len(self.targets)))

    # Targets -------------------------------------------------------------

    def _build_targets(self, targets: Any) -> list[WebhookTarget]:
        if isinstance(targets, Mapping):
            named = list(targets.items())
        elif isinstance(targets, Sequence) and not isinstance(targets, (str, bytes)):
            named = [(f"replica-{i}", t) for i, t in enumerate(targets)]
        else:
            named = [("replica-0", targets)]
        return [self._make_target(name, target) for name, target in named]

    def _make_target(self, name: str, target: Any) -> WebhookTarget:
        if isinstance(target, httpx.AsyncClient):
            return WebhookTarget(name, target, owns_client=False)
        if isinstance(target, str):
            client = httpx.AsyncClient(base_url=target.rstrip("/"), timeout=self.timeout)
        elif callable(target):
            client = httpx.AsyncClient(transport=httpx.ASGITransport(app=target),
                                       base_url=IN_PROCESS_BASE_URL, timeout=self.timeout)
        else:
            raise TypeError(f"Unsupported webhook target: {target!r}")
        return WebhookTarget(name, client)

    @property
    def target_names(self) -> list[str]:
        return [t.name for t in self.targets]

    def pick_target(self, target: int | str | None = None) -> WebhookTarget:
        """``None`` takes the next target round-robin; an int or a name selects one."""
        if target is None:
            return self.targets[next(self._rotation)]
        if isinstance(target, int):
            return self.targets[target]
        for candidate in self.targets:
            if candidate.name == target:
                return candidate
        raise KeyError(f"Unknown webhook target: {target!r}")

    async def aclose(self) -> None:
        for target in self.targets:
            if target.owns_client:
                await target.client.aclose()

    async def __aenter__(self) -> "WebhookDriver":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.aclose()

    # Signing -------------------------------------------------------------

    def signature_for(self, body: bytes, mode: SignatureMode | str = SignatureMode.VALID) -> str | None:
        mode = SignatureMode(mode)
        if mode is SignatureMode.MISSING:
            return None
        if mode is SignatureMode.MALFORMED:
            return "sha256=not-a-valid-hex-digest"
        if mode is SignatureMode.WRONG_SECRET:
            return sign_body(body, "wrong-" + secrets.token_hex(16))
        if not self.app_secret:
            raise ValueError(f"app_secret is required for SignatureMode.{mode.name}")
        if mode is SignatureMode.TAMPERED:
            return sign_body(body + b" ", self.app_secret)
        return sign_body(body, self.app_secret)

    # Webhook deliveries --------------------------------------------------

    async def send(self,
                   envelope: dict[str, Any] | bytes,
                   *,
                   target: int | str | None = None,
                   signature: SignatureMode | str = SignatureMode.VALID,
                   signature_header: str | None = None,
                   headers: Mapping[str, str] | None = None) -> WebhookResult:
        """POSTs one webhook.

        ``envelope`` may be raw bytes to send an exact body. ``signature_header``
        overrides the computed header value verbatim.
        """
        body = envelope if isinstance(envelope, bytes) else dumps(envelope)
        chosen = self.pick_target(target)
        value = signature_header if signature_header is not None else self.signature_for(body, signature)
        request_headers = {"Content-Type": "application/json", **(headers or {})}
        if value is not None:
            request_headers[SIGNATURE_HEADER] = value
        response = await chosen.client.post(self.endpoint, content=body, headers=request_headers)
        return WebhookResult(target=chosen.name, status_code=response.status_code, body=body,
                             signature=value, wamid=_wamid_of(envelope, body), response=response)

    async def send_text(self, text: str, **kwargs: Any) -> WebhookResult:
        """Shortcut: builds a text envelope with :attr:`builder` and sends it.
        Builder options (``wamid``, ``wa_id``...) and :meth:`send` options are both accepted."""
        send_options = {k: kwargs.pop(k) for k in ("target", "signature", "signature_header", "headers")
                        if k in kwargs}
        return await self.send(self.builder.text(text, **kwargs), **send_options)

    async def send_duplicates(self,
                              envelope: dict[str, Any],
                              copies: int = 2,
                              *,
                              concurrent: bool = False,
                              targets: Sequence[int | str] | None = None,
                              spread: bool = False,
                              signature: SignatureMode | str = SignatureMode.VALID) -> list[WebhookResult]:
        """Delivers the exact same body (same ``wamid``) ``copies`` times, like a
        Meta retry storm.

        Copies go to ``targets[i % len(targets)]`` when given, rotate over every
        target when ``spread`` is true, and otherwise all hit the next target.
        ``concurrent`` sends them at the same time instead of one after another.
        """
        if copies < 1:
            raise ValueError("copies must be >= 1")
        body = dumps(envelope)
        if targets:
            chosen = [targets[i % len(targets)] for i in range(copies)]
        elif spread:
            chosen = [self.pick_target().name for _ in range(copies)]
        else:
            name = self.pick_target().name
            chosen = [name] * copies

        sends = [self.send(body, target=t, signature=signature) for t in chosen]
        if concurrent:
            return list(await asyncio.gather(*sends))
        return [await s for s in sends]

    async def broadcast(self, envelope: dict[str, Any], **kwargs: Any) -> list[WebhookResult]:
        """Sends the same body once to every target."""
        body = dumps(envelope)
        return [await self.send(body, target=t.name, **kwargs) for t in self.targets]

    # Verification handshake ---------------------------------------------

    async def verify(self,
                     challenge: str | int | None = None,
                     *,
                     verify_token: str | None = None,
                     mode: str = "subscribe",
                     target: int | str | None = None) -> httpx.Response:
        """Sends Meta's ``GET`` subscription handshake. Returns the raw response;
        a valid token answers 200 with the challenge echoed back."""
        token = verify_token if verify_token is not None else self.verify_token
        if token is None:
            raise ValueError("verify_token is required")
        challenge = challenge if challenge is not None else secrets.randbelow(10 ** 9)
        params = {"hub.mode": mode, "hub.verify_token": token, "hub.challenge": str(challenge)}
        return await self.pick_target(target).client.get(self.endpoint, params=params)


def _wamid_of(envelope: dict[str, Any] | bytes, body: bytes) -> str | None:
    if isinstance(envelope, dict):
        return envelope_wamid(envelope)
    try:
        return envelope_wamid(json.loads(body))
    except ValueError:
        return None
