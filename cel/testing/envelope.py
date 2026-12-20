"""Builders for Meta WhatsApp Cloud API webhook payloads.

Every builder returns the full envelope Meta POSTs to the webhook::

    {"object": "whatsapp_business_account",
     "entry": [{"id": <WABA id>,
                "changes": [{"field": "messages", "value": {...}}]}]}

Pass the same ``wamid`` to two builds to reproduce a Meta retry of one message.
"""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from typing import Any, Callable, Iterable, Literal

__all__ = [
    "DEFAULT_DISPLAY_PHONE_NUMBER",
    "DEFAULT_PHONE_NUMBER_ID",
    "DEFAULT_WABA_ID",
    "DEFAULT_WA_ID",
    "MetaEnvelopeBuilder",
    "StatusType",
    "dumps",
    "envelope_wamid",
    "new_wamid",
]

DEFAULT_WABA_ID = "100000000000001"
DEFAULT_PHONE_NUMBER_ID = "100000000000002"
DEFAULT_DISPLAY_PHONE_NUMBER = "15550000000"
DEFAULT_WA_ID = "15551234567"

StatusType = Literal["sent", "delivered", "read", "failed"]

_FAILED_STATUS_ERROR = {
    "code": 131026,
    "title": "Message undeliverable",
    "message": "Message undeliverable",
    "error_data": {"details": "Message could not be delivered (test double)."},
}


def new_wamid() -> str:
    """A random id shaped like a Meta ``wamid``."""
    return "wamid." + base64.b64encode(secrets.token_bytes(30)).decode("ascii")


def dumps(envelope: dict[str, Any]) -> bytes:
    """Compact JSON bytes, i.e. the exact body the driver signs and sends."""
    return json.dumps(envelope, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def envelope_wamid(envelope: dict[str, Any]) -> str | None:
    """The ``wamid`` of the first message or status in an envelope."""
    try:
        value = envelope["entry"][0]["changes"][0]["value"]
    except (KeyError, IndexError, TypeError):
        return None
    for key in ("messages", "statuses"):
        items = value.get(key) or []
        if items:
            return items[0].get("id")
    return None


class MetaEnvelopeBuilder:
    """Builds inbound webhook envelopes for one business number and one user.

    Args:
        phone_number_id: Business phone number id (``metadata.phone_number_id``).
        display_phone_number: Business display number; WhatsappConnector filters
            on it when ``allowed_numbers`` is set.
        waba_id: WhatsApp Business Account id (``entry[0].id``).
        wa_id: Default sender wa_id.
        profile_name: Default sender profile name.
        clock: Returns the unix timestamp used for ``timestamp`` fields.
    """

    def __init__(self,
                 phone_number_id: str = DEFAULT_PHONE_NUMBER_ID,
                 display_phone_number: str = DEFAULT_DISPLAY_PHONE_NUMBER,
                 waba_id: str = DEFAULT_WABA_ID,
                 wa_id: str = DEFAULT_WA_ID,
                 profile_name: str = "Test User",
                 clock: Callable[[], float] = time.time):
        self.phone_number_id = phone_number_id
        self.display_phone_number = display_phone_number
        self.waba_id = waba_id
        self.wa_id = wa_id
        self.profile_name = profile_name
        self.clock = clock

    # Envelope plumbing ---------------------------------------------------

    def _timestamp(self, timestamp: int | str | None) -> str:
        return str(int(self.clock()) if timestamp is None else int(timestamp))

    def _value(self, **fields: Any) -> dict[str, Any]:
        return {
            "messaging_product": "whatsapp",
            "metadata": {
                "display_phone_number": self.display_phone_number,
                "phone_number_id": self.phone_number_id,
            },
            **fields,
        }

    def wrap(self, value: dict[str, Any], field: str = "messages") -> dict[str, Any]:
        """Wraps a change ``value`` into a full webhook envelope."""
        return {
            "object": "whatsapp_business_account",
            "entry": [{"id": self.waba_id, "changes": [{"value": value, "field": field}]}],
        }

    def message(self,
                type: str,
                content: dict[str, Any] | None = None,
                *,
                wamid: str | None = None,
                wa_id: str | None = None,
                profile_name: str | None = None,
                timestamp: int | str | None = None,
                context: dict[str, Any] | None = None) -> dict[str, Any]:
        """Envelope for one inbound message of any ``type``.

        ``content`` goes under the key named after ``type`` (e.g. ``{"body": ...}``
        for ``text``). The typed builders below cover the common cases.
        """
        sender = wa_id or self.wa_id
        msg: dict[str, Any] = {
            "from": sender,
            "id": wamid or new_wamid(),
            "timestamp": self._timestamp(timestamp),
            "type": type,
        }
        if context:
            msg["context"] = context
        if content is not None:
            msg[type] = content
        contacts = [{"profile": {"name": profile_name or self.profile_name}, "wa_id": sender}]
        return self.wrap(self._value(contacts=contacts, messages=[msg]))

    # Inbound messages ----------------------------------------------------

    def text(self, body: str, **kwargs: Any) -> dict[str, Any]:
        return self.message("text", {"body": body}, **kwargs)

    def button_reply(self, id: str, title: str, *, reply_to: str | None = None,
                     **kwargs: Any) -> dict[str, Any]:
        """Tap on a reply button. ``reply_to`` is the wamid of the message with the buttons."""
        return self.message(
            "interactive",
            {"type": "button_reply", "button_reply": {"id": id, "title": title}},
            context=_reply_context(reply_to, self.display_phone_number),
            **kwargs,
        )

    def list_reply(self, id: str, title: str, description: str | None = None, *,
                   reply_to: str | None = None, **kwargs: Any) -> dict[str, Any]:
        """Pick of a list row. ``reply_to`` is the wamid of the list message."""
        row = {"id": id, "title": title}
        if description is not None:
            row["description"] = description
        return self.message(
            "interactive",
            {"type": "list_reply", "list_reply": row},
            context=_reply_context(reply_to, self.display_phone_number),
            **kwargs,
        )

    def image(self, media_id: str, *, mime_type: str = "image/jpeg", sha256: str | None = None,
              caption: str | None = None, content: bytes | None = None, **kwargs: Any) -> dict[str, Any]:
        """Image message. Pass the fixture ``content`` to derive a matching ``sha256``."""
        return self.message("image", _media(media_id, mime_type, sha256, content, caption=caption), **kwargs)

    def audio(self, media_id: str, *, mime_type: str = "audio/ogg; codecs=opus", voice: bool = False,
              sha256: str | None = None, content: bytes | None = None, **kwargs: Any) -> dict[str, Any]:
        media = _media(media_id, mime_type, sha256, content)
        media["voice"] = voice
        return self.message("audio", media, **kwargs)

    def voice(self, media_id: str, **kwargs: Any) -> dict[str, Any]:
        """Voice note: an ``audio`` message with ``voice: true``."""
        return self.audio(media_id, voice=True, **kwargs)

    def document(self, media_id: str, filename: str, *, mime_type: str = "application/pdf",
                 caption: str | None = None, sha256: str | None = None, content: bytes | None = None,
                 **kwargs: Any) -> dict[str, Any]:
        media = _media(media_id, mime_type, sha256, content, caption=caption)
        media["filename"] = filename
        return self.message("document", media, **kwargs)

    def location(self, latitude: float, longitude: float, *, name: str | None = None,
                 address: str | None = None, **kwargs: Any) -> dict[str, Any]:
        location: dict[str, Any] = {"latitude": latitude, "longitude": longitude}
        if name is not None:
            location["name"] = name
        if address is not None:
            location["address"] = address
        return self.message("location", location, **kwargs)

    def contacts(self, contacts: Iterable[dict[str, Any]] | None = None, *,
                 formatted_name: str = "Jane Doe", phone: str = "+1 555 000 1111",
                 **kwargs: Any) -> dict[str, Any]:
        """Shared contact cards. Without ``contacts``, one card is built from
        ``formatted_name`` and ``phone``."""
        if contacts is None:
            first, _, last = formatted_name.partition(" ")
            contacts = [{
                "name": {"formatted_name": formatted_name, "first_name": first, "last_name": last},
                "phones": [{"phone": phone, "wa_id": "".join(c for c in phone if c.isdigit()),
                            "type": "CELL"}],
            }]
        return self.message("contacts", list(contacts), **kwargs)

    def reaction(self, message_id: str, emoji: str = "\U0001F44D", **kwargs: Any) -> dict[str, Any]:
        """Reaction to ``message_id``. An empty ``emoji`` removes a reaction."""
        return self.message("reaction", {"message_id": message_id, "emoji": emoji}, **kwargs)

    # Delivery statuses ---------------------------------------------------

    def status(self, message_id: str, status: StatusType = "delivered", *,
               recipient_id: str | None = None, timestamp: int | str | None = None,
               errors: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """Status update for an outbound message (``sent``, ``delivered``, ``read``, ``failed``)."""
        entry: dict[str, Any] = {
            "id": message_id,
            "status": status,
            "timestamp": self._timestamp(timestamp),
            "recipient_id": recipient_id or self.wa_id,
        }
        if status in ("sent", "delivered"):
            entry["conversation"] = {"id": "CONVERSATION_" + secrets.token_hex(8),
                                     "origin": {"type": "service"}}
            entry["pricing"] = {"billable": True, "pricing_model": "PMP", "category": "service"}
        if status == "failed":
            entry["errors"] = errors or [dict(_FAILED_STATUS_ERROR)]
        elif errors:
            entry["errors"] = errors
        return self.wrap(self._value(statuses=[entry]))


def _reply_context(reply_to: str | None, business_number: str) -> dict[str, Any] | None:
    return {"from": business_number, "id": reply_to} if reply_to else None


def _media(media_id: str, mime_type: str, sha256: str | None, content: bytes | None,
           caption: str | None = None) -> dict[str, Any]:
    if sha256 is None:
        digest = hashlib.sha256(content if content is not None else media_id.encode()).digest()
        sha256 = base64.b64encode(digest).decode("ascii")
    media: dict[str, Any] = {"id": media_id, "mime_type": mime_type, "sha256": sha256}
    if caption is not None:
        media["caption"] = caption
    return media
