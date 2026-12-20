"""Where ChatwootMiddleware keeps which conversations a human agent took over.

The Chatwoot webhook that reports an assignment can reach any pod, and the next
user message can reach another one, so with several pods the assignment must
live in a shared store such as Redis.

An assignment is recorded under the Chatwoot conversation id and, when known,
under the contact identifier (the Cel.ai session id), so a pod that never saw
the conversation can still tell that the session is handled by an agent.
"""
from __future__ import annotations

import time
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from redis.asyncio import Redis


DEFAULT_ASSIGNMENT_KEY_PREFIX = "cel:chatwoot:assignment"
DEFAULT_ASSIGNMENT_TTL_SECONDS = 7 * 24 * 60 * 60


class ChatwootAssignmentStore(ABC):
    """Records whether a Chatwoot conversation is assigned to a human agent."""

    @abstractmethod
    async def set_assigned(self,
                           conversation_id: Optional[int | str],
                           identifier: Optional[str] = None,
                           assigned: bool = True) -> None:
        """Mark (``assigned=True``) or unmark the conversation and the contact identifier."""

    @abstractmethod
    async def is_assigned(self,
                          conversation_id: Optional[int | str] = None,
                          identifier: Optional[str] = None) -> bool:
        """True if the conversation or the contact identifier is marked as assigned."""

    @staticmethod
    def _refs(conversation_id, identifier) -> list[str]:
        refs = []
        if conversation_id not in (None, ""):
            refs.append(f"conversation:{conversation_id}")
        if identifier not in (None, ""):
            refs.append(f"contact:{identifier}")
        return refs


class InMemoryChatwootAssignmentStore(ChatwootAssignmentStore):
    """Process-local store, for a single worker. Entries expire after ``ttl_seconds``
    (None keeps them until unassigned)."""

    def __init__(self, ttl_seconds: Optional[int] = DEFAULT_ASSIGNMENT_TTL_SECONDS):
        self.ttl_seconds = ttl_seconds
        self._expires_at: dict[str, Optional[float]] = {}

    async def set_assigned(self, conversation_id, identifier=None, assigned=True) -> None:
        expires_at = None if self.ttl_seconds is None else time.monotonic() + self.ttl_seconds
        for ref in self._refs(conversation_id, identifier):
            if assigned:
                self._expires_at[ref] = expires_at
            else:
                self._expires_at.pop(ref, None)

    async def is_assigned(self, conversation_id=None, identifier=None) -> bool:
        now = time.monotonic()
        for ref in self._refs(conversation_id, identifier):
            if ref not in self._expires_at:
                continue
            expires_at = self._expires_at[ref]
            if expires_at is None or expires_at > now:
                return True
            del self._expires_at[ref]
        return False


class RedisChatwootAssignmentStore(ChatwootAssignmentStore):
    """Store shared by every pod using the same Redis.

    Keys: ``<key_prefix>[:<namespace>]:conversation:<id>`` and
    ``<key_prefix>[:<namespace>]:contact:<identifier>``, written with ``ttl_seconds``
    (None: no expiry) so abandoned assignments do not accumulate.

    Args:
        redis: An async Redis client (``redis.asyncio.Redis``).
        key_prefix: Prefix of every key.
        namespace: Optional namespace (tenant/partner) added after the prefix.
        ttl_seconds: Expiration of an assignment. Defaults to 7 days.
    """

    def __init__(self,
                 redis: "Redis",
                 key_prefix: str = DEFAULT_ASSIGNMENT_KEY_PREFIX,
                 namespace: str = "",
                 ttl_seconds: Optional[int] = DEFAULT_ASSIGNMENT_TTL_SECONDS):
        if redis is None:
            raise ValueError("RedisChatwootAssignmentStore requires a redis client")
        if ttl_seconds is not None and ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be greater than 0")
        self.redis = redis
        self.key_prefix = key_prefix or ""
        self.namespace = namespace or ""
        self.ttl_seconds = ttl_seconds

    def _key(self, ref: str) -> str:
        return ":".join(p for p in (self.key_prefix, self.namespace, ref) if p)

    async def set_assigned(self, conversation_id, identifier=None, assigned=True) -> None:
        keys = [self._key(ref) for ref in self._refs(conversation_id, identifier)]
        if not keys:
            return
        if not assigned:
            await self.redis.delete(*keys)
            return
        async with self.redis.pipeline(transaction=True) as pipe:
            for key in keys:
                pipe.set(key, "1", ex=self.ttl_seconds)
            await pipe.execute()

    async def is_assigned(self, conversation_id=None, identifier=None) -> bool:
        keys = [self._key(ref) for ref in self._refs(conversation_id, identifier)]
        if not keys:
            return False
        return await self.redis.exists(*keys) > 0
