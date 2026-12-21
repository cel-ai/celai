"""Helpers shared by several connectors.

Keep this module free of connector SDK imports (aiogram, pywa, livekit...) so any
connector can use it without pulling in another connector's dependencies.
"""
import hashlib


def hash_token(token: str) -> str:
    """Hash the token using SHA256. Returns last 8 characters of the hash."""
    return hashlib.sha256(token.encode()).hexdigest()[-8:]
