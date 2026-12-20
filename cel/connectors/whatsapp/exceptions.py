"""Custom exceptions for the WhatsApp connector."""
from __future__ import annotations

from typing import Any


class WhatsAppMediaError(Exception):
    """Raised when a media lookup or download fails.

    Carries structured context for logging and debugging: the media_id,
    HTTP status (when applicable), the reason, and the raw response body.
    """

    def __init__(
        self,
        message: str,
        *,
        media_id: str | None = None,
        status_code: int | None = None,
        reason: str | None = None,
        response_body: Any = None,
        wamid: str | None = None,
    ):
        super().__init__(message)
        self.media_id = media_id
        self.status_code = status_code
        self.reason = reason
        self.response_body = response_body
        self.wamid = wamid

    def __str__(self) -> str:
        parts = [super().__str__()]
        if self.media_id:
            parts.append(f"media_id={self.media_id}")
        if self.status_code is not None:
            parts.append(f"status={self.status_code}")
        if self.reason:
            parts.append(f"reason={self.reason}")
        if self.wamid:
            parts.append(f"wamid={self.wamid}")
        return " ".join(parts)

    def to_dict(self) -> dict:
        """Structured representation for logging."""
        return {
            "error": self.args[0] if self.args else "WhatsAppMediaError",
            "media_id": self.media_id,
            "status_code": self.status_code,
            "reason": self.reason,
            "wamid": self.wamid,
        }
