"""
Pluggable webhook message deduplication for WhatsApp connector.

Provides interfaces and implementations to deduplicate Meta's at-least-once
webhook deliveries by message ID (wamid).
"""
from __future__ import annotations

import abc
import asyncio
import time
from collections import OrderedDict
from typing import TYPE_CHECKING

from loguru import logger as log

if TYPE_CHECKING:
    from redis.asyncio import Redis


class MessageDeduplicator(abc.ABC):
    """Abstract interface for webhook message deduplication.

    Implementations track seen message IDs and reject duplicates.
    """

    @abc.abstractmethod
    async def is_duplicate(self, key: str) -> bool:
        """Check if a message key has been seen before.

        Args:
            key: The unique message identifier (e.g., wamid).

        Returns:
            True if this key was already seen (duplicate), False if first occurrence.
        """
        raise NotImplementedError

    async def close(self) -> None:
        """Clean up resources. No-op by default."""
        pass


class NoOpDeduplicator(MessageDeduplicator):
    """No-op deduplicator that never reports duplicates.

    Use as the default when no deduplication is configured, maintaining
    full backward compatibility.
    """

    async def is_duplicate(self, key: str) -> bool:
        return False


class InMemoryDeduplicator(MessageDeduplicator):
    """In-memory deduplicator with TTL and optional LRU cap.

    Suitable for single-instance deployments or development.
    Thread-safe for concurrent async access via lock.

    Args:
        ttl_seconds: Time-to-live for entries in seconds. Defaults to 86400 (24h).
        max_entries: Maximum number of entries before LRU eviction. Defaults to 100000.
        namespace: Optional namespace prefix for logical isolation. Defaults to "".
    """

    def __init__(
        self,
        ttl_seconds: int = 86400,
        max_entries: int = 100000,
        namespace: str = "",
    ):
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self.namespace = namespace
        self._cache: OrderedDict[str, float] = OrderedDict()
        self._lock = asyncio.Lock()

    def _make_key(self, key: str) -> str:
        if self.namespace:
            return f"{self.namespace}:{key}"
        return key

    async def is_duplicate(self, key: str) -> bool:
        full_key = self._make_key(key)
        now = time.monotonic()

        async with self._lock:
            self._evict_expired(now)

            if full_key in self._cache:
                self._cache.move_to_end(full_key)
                return True

            self._cache[full_key] = now + self.ttl_seconds
            self._cache.move_to_end(full_key)

            while len(self._cache) > self.max_entries:
                self._cache.popitem(last=False)

            return False

    def _evict_expired(self, now: float) -> None:
        """Remove entries that have passed their TTL."""
        expired = [k for k, exp in self._cache.items() if exp <= now]
        for k in expired:
            del self._cache[k]


class RedisDeduplicator(MessageDeduplicator):
    """Redis-based deduplicator using atomic SET NX EX.

    Suitable for multi-instance deployments where deduplication must be
    shared across pods/workers.

    Args:
        redis: An async Redis client (redis.asyncio.Redis).
        ttl_seconds: Time-to-live for entries in seconds. Defaults to 86400 (24h).
        key_prefix: Prefix for Redis keys. Defaults to "cel:whatsapp:dedup".
        namespace: Optional namespace for tenant/partner isolation. Defaults to "".
    """

    def __init__(
        self,
        redis: "Redis",
        ttl_seconds: int = 86400,
        key_prefix: str = "cel:whatsapp:dedup",
        namespace: str = "",
    ):
        self.redis = redis
        self.ttl_seconds = ttl_seconds
        self.key_prefix = key_prefix
        self.namespace = namespace

    def _make_key(self, key: str) -> str:
        parts = [self.key_prefix]
        if self.namespace:
            parts.append(self.namespace)
        parts.append(key)
        return ":".join(parts)

    async def is_duplicate(self, key: str) -> bool:
        full_key = self._make_key(key)
        result = await self.redis.set(
            full_key,
            "1",
            nx=True,
            ex=self.ttl_seconds,
        )
        is_new = result is not None
        if not is_new:
            log.debug(f"Duplicate message detected: {key[:20]}...")
        return not is_new


def extract_wamid(data: dict) -> str | None:
    """Extract the wamid (message ID) from a WhatsApp webhook payload.

    Args:
        data: The parsed webhook JSON payload.

    Returns:
        The message ID if present, None otherwise.
    """
    try:
        messages = data["entry"][0]["changes"][0]["value"].get("messages", [])
        if messages:
            return messages[0].get("id")
    except (KeyError, IndexError, TypeError):
        pass
    return None
