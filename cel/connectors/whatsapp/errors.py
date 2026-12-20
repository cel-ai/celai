"""Typed exceptions for the WhatsApp connector."""

from __future__ import annotations

from typing import Any


class WhatsAppMediaError(Exception):
    """Raised when a media lookup or download fails.

    Attributes:
        media_id: The Graph API media ID that was queried.
        status_code: HTTP status code of the failed response, if available.
        reason: Human-readable error description.
        raw_response: The raw response body when available (for debugging).
    """

    def __init__(
        self,
        message: str,
        *,
        media_id: str | None = None,
        status_code: int | None = None,
        reason: str | None = None,
        raw_response: Any = None,
    ):
        super().__init__(message)
        self.media_id = media_id
        self.status_code = status_code
        self.reason = reason or message
        self.raw_response = raw_response

    def __str__(self) -> str:
        parts = [self.args[0] if self.args else "Media error"]
        if self.media_id:
            parts.append(f"media_id={self.media_id}")
        if self.status_code:
            parts.append(f"status={self.status_code}")
        return " ".join(parts)

    def __repr__(self) -> str:
        return (
            f"{self.__class__.__name__}({self.args[0]!r}, media_id={self.media_id!r}, "
            f"status_code={self.status_code!r}, reason={self.reason!r})"
        )
