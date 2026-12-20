"""Per-session locks that serialize incoming messages in MessageGateway.

A session lock guarantees that, for a given lock key (by default the lead's
session id), only one message is processed at a time: incoming middlewares,
the assistant turn and the response delivery of a message finish before the
next message of the same session starts.

Two providers are included:

- ``InMemorySessionLockProvider``: one ``asyncio.Lock`` per key. Only
  serializes messages inside a single process/event loop (local development,
  single worker deployments).
- ``RedisSessionLockProvider``: a Redis lock (``SET NX PX`` + owner token,
  atomic Lua release and a renewal watchdog). Serializes messages across
  workers and pods sharing the same Redis.

Custom backends implement ``BaseSessionLockProvider.acquire`` and
``BaseSessionLockProvider.release``.
"""
import asyncio
import random
from abc import ABC, abstractmethod
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, AsyncIterator, Callable, Optional
from uuid import uuid4

from loguru import logger as log
from redis import asyncio as aioredis
from redis.exceptions import RedisError

if TYPE_CHECKING:
    from cel.gateway.model.conversation_lead import ConversationLead


DEFAULT_SESSION_LOCK_PREFIX = "cel:session_lock:"
DEFAULT_SESSION_LOCK_TTL_MS = 30_000
DEFAULT_SESSION_LOCK_ACQUIRE_TIMEOUT_S = 120.0


class SessionLockError(Exception):
    """Base class for session lock errors."""


class SessionLockTimeoutError(SessionLockError, TimeoutError):
    """The lock could not be acquired before ``acquire_timeout_s`` expired."""

    def __init__(self, lock_key: str, timeout_s: Optional[float]):
        self.lock_key = lock_key
        self.timeout_s = timeout_s
        super().__init__(f"Timed out after {timeout_s}s waiting for session lock '{lock_key}'")


@dataclass
class SessionLockHandle:
    """An acquired lock. Pass it back to the provider's ``release()``.

    ``lost`` becomes True when a provider detects that the lock expired or was
    taken over while it was held (e.g. Redis renewal found another owner)."""
    lock_key: str
    token: str
    lost: bool = False
    released: bool = False
    _watchdog: Optional[asyncio.Task] = field(default=None, repr=False, compare=False)


class BaseSessionLockProvider(ABC):
    """Pluggable lock used by MessageGateway to serialize messages per session.

    ``acquire()`` blocks until the lock for ``lock_key`` is held by the caller
    or raises ``SessionLockTimeoutError``. ``release()`` must be safe to call
    once per handle and must never release a lock held by someone else.
    Locks are not reentrant: acquiring a key twice from the same turn waits
    for the first acquisition to be released.
    """

    @abstractmethod
    async def acquire(self, lock_key: str) -> SessionLockHandle:
        ...

    @abstractmethod
    async def release(self, handle: SessionLockHandle) -> bool:
        """Release the lock. Returns False if the lock was no longer owned."""
        ...

    @asynccontextmanager
    async def lock(self, lock_key: str) -> AsyncIterator[SessionLockHandle]:
        handle = await self.acquire(lock_key)
        try:
            yield handle
        finally:
            await self.release(handle)


class _InMemoryLockEntry:
    __slots__ = ("lock", "users")

    def __init__(self):
        self.lock = asyncio.Lock()
        # holder + waiters; the entry is dropped when it reaches zero
        self.users = 0


class InMemorySessionLockProvider(BaseSessionLockProvider):
    """``asyncio.Lock`` per key, for a single process and event loop.

    Entries are removed as soon as no task holds or waits for them, so the
    number of tracked keys is bounded by the number of active sessions.

    Args:
        acquire_timeout_s: Max seconds to wait for a lock, None waits forever.
        key_prefix: Prefix added to every lock key.
    """

    def __init__(self,
                 acquire_timeout_s: Optional[float] = DEFAULT_SESSION_LOCK_ACQUIRE_TIMEOUT_S,
                 key_prefix: str = DEFAULT_SESSION_LOCK_PREFIX):
        self.acquire_timeout_s = acquire_timeout_s
        self.key_prefix = key_prefix or ""
        self._locks: dict[str, _InMemoryLockEntry] = {}

    def full_key(self, lock_key: str) -> str:
        return f"{self.key_prefix}{lock_key}"

    def __len__(self) -> int:
        return len(self._locks)

    async def acquire(self, lock_key: str) -> SessionLockHandle:
        key = self.full_key(lock_key)
        entry = self._locks.get(key)
        if entry is None:
            entry = self._locks[key] = _InMemoryLockEntry()
        entry.users += 1
        try:
            if self.acquire_timeout_s is None:
                await entry.lock.acquire()
            else:
                await asyncio.wait_for(entry.lock.acquire(), timeout=self.acquire_timeout_s)
        except asyncio.TimeoutError:
            self._forget(key, entry)
            raise SessionLockTimeoutError(lock_key, self.acquire_timeout_s) from None
        except BaseException:
            self._forget(key, entry)
            raise
        return SessionLockHandle(lock_key=key, token=uuid4().hex)

    async def release(self, handle: SessionLockHandle) -> bool:
        if handle.released:
            return False
        handle.released = True
        entry = self._locks.get(handle.lock_key)
        if entry is None or not entry.lock.locked():
            return False
        entry.lock.release()
        self._forget(handle.lock_key, entry)
        return True

    def _forget(self, key: str, entry: _InMemoryLockEntry):
        entry.users -= 1
        if entry.users <= 0 and self._locks.get(key) is entry:
            del self._locks[key]


# Delete the key only if it still holds our token.
_RELEASE_SCRIPT = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""

# Extend the TTL only if the key still holds our token.
_RENEW_SCRIPT = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("pexpire", KEYS[1], ARGV[2])
else
    return 0
end
"""


class RedisSessionLockProvider(BaseSessionLockProvider):
    """Distributed session lock for multi-worker / multi-pod deployments.

    - Acquire: ``SET <key> <token> NX PX <ttl_ms>`` with a random owner token,
      retried with jittered exponential backoff until ``acquire_timeout_s``.
    - Release: Lua script that deletes the key only if it holds our token, so
      a worker whose lock expired can never release another worker's lock.
    - Renewal: while held, a background task extends the TTL every
      ``renew_interval_ms`` (default ``ttl_ms / 3``) with a token-checked
      ``PEXPIRE``, so long assistant turns keep the lock. If the process dies,
      the lock expires after ``ttl_ms``.

    Args:
        redis: An ``redis.asyncio.Redis`` client. Either ``redis`` or
            ``redis_url`` must be provided.
        redis_url: URL used to create a client when ``redis`` is not given.
        key_prefix: Prefix added to every lock key.
        ttl_ms: Lock expiration in milliseconds, renewed while the lock is held.
        acquire_timeout_s: Max seconds to wait for a lock, None waits forever.
        retry_interval_s: First wait between acquire attempts.
        max_retry_interval_s: Upper bound for the backoff between attempts.
        renew_interval_ms: Renewal period, defaults to ``ttl_ms / 3``.
    """

    def __init__(self,
                 redis: Optional[aioredis.Redis] = None,
                 redis_url: Optional[str] = None,
                 key_prefix: str = DEFAULT_SESSION_LOCK_PREFIX,
                 ttl_ms: int = DEFAULT_SESSION_LOCK_TTL_MS,
                 acquire_timeout_s: Optional[float] = DEFAULT_SESSION_LOCK_ACQUIRE_TIMEOUT_S,
                 retry_interval_s: float = 0.05,
                 max_retry_interval_s: float = 0.5,
                 renew_interval_ms: Optional[int] = None):
        if redis is None and not redis_url:
            raise ValueError("RedisSessionLockProvider requires a redis client or a redis_url")
        if ttl_ms <= 0:
            raise ValueError("ttl_ms must be greater than 0")
        if retry_interval_s <= 0 or max_retry_interval_s <= 0:
            raise ValueError("retry intervals must be greater than 0")

        self.redis = redis if redis is not None else aioredis.Redis.from_url(redis_url)
        self.key_prefix = key_prefix or ""
        self.ttl_ms = int(ttl_ms)
        self.acquire_timeout_s = acquire_timeout_s
        self.retry_interval_s = retry_interval_s
        self.max_retry_interval_s = max(max_retry_interval_s, retry_interval_s)
        self.renew_interval_ms = int(renew_interval_ms or max(1, self.ttl_ms // 3))
        if self.renew_interval_ms >= self.ttl_ms:
            raise ValueError("renew_interval_ms must be lower than ttl_ms")

        self._release_script = self.redis.register_script(_RELEASE_SCRIPT)
        self._renew_script = self.redis.register_script(_RENEW_SCRIPT)

    def full_key(self, lock_key: str) -> str:
        return f"{self.key_prefix}{lock_key}"

    async def acquire(self, lock_key: str) -> SessionLockHandle:
        key = self.full_key(lock_key)
        token = uuid4().hex
        loop = asyncio.get_running_loop()
        deadline = None if self.acquire_timeout_s is None else loop.time() + self.acquire_timeout_s
        delay = self.retry_interval_s

        while True:
            if await self.redis.set(key, token, nx=True, px=self.ttl_ms):
                break
            if deadline is not None:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise SessionLockTimeoutError(lock_key, self.acquire_timeout_s)
                sleep_for = min(delay * random.uniform(0.5, 1.0), remaining)
            else:
                sleep_for = delay * random.uniform(0.5, 1.0)
            await asyncio.sleep(sleep_for)
            delay = min(delay * 2, self.max_retry_interval_s)

        handle = SessionLockHandle(lock_key=key, token=token)
        handle._watchdog = asyncio.create_task(self._renew_loop(handle),
                                               name=f"session-lock-renew:{key}")
        return handle

    async def release(self, handle: SessionLockHandle) -> bool:
        if handle.released:
            return False
        handle.released = True
        await self._stop_watchdog(handle)
        try:
            # Shielded so a cancelled turn still frees the lock instead of waiting for the TTL.
            released = bool(await asyncio.shield(
                self._release_script(keys=[handle.lock_key], args=[handle.token])))
        except RedisError as e:
            log.error(f"Session lock '{handle.lock_key}' release failed, it will expire "
                      f"in at most {self.ttl_ms}ms: {e}")
            return False
        if not released:
            log.warning(f"Session lock '{handle.lock_key}' was no longer owned at release")
        return released

    async def _stop_watchdog(self, handle: SessionLockHandle):
        task = handle._watchdog
        handle._watchdog = None
        if task is None or task.done():
            return
        task.cancel()
        # asyncio.wait does not raise the watchdog's CancelledError, which would be
        # indistinguishable from a cancellation of the releasing task itself.
        await asyncio.wait([task])

    async def _renew_loop(self, handle: SessionLockHandle):
        interval_s = self.renew_interval_ms / 1000
        while True:
            await asyncio.sleep(interval_s)
            try:
                renewed = await self._renew_script(keys=[handle.lock_key],
                                                   args=[handle.token, self.ttl_ms])
            except RedisError as e:
                log.warning(f"Session lock '{handle.lock_key}' renewal failed, retrying: {e}")
                continue
            if not renewed:
                handle.lost = True
                log.error(f"Session lock '{handle.lock_key}' was lost before release: "
                          f"messages of this session may now be processed concurrently")
                return


def _partner_id_of(lead: "ConversationLead") -> Optional[str]:
    partner_id = getattr(lead, "partner_id", None)
    if partner_id is None:
        metadata = getattr(lead, "metadata", None)
        if isinstance(metadata, dict):
            partner_id = metadata.get("partner_id")
    return None if partner_id in (None, "") else str(partner_id)


def build_session_lock_key(lead: "ConversationLead",
                           include_partner_id: bool = False,
                           lock_key_fn: Optional[Callable[["ConversationLead"], str]] = None) -> str:
    """Lock key for a lead (the provider adds its prefix).

    - ``lock_key_fn`` given: its result is used as is.
    - Otherwise ``lead.get_session_id()``, prefixed with ``<partner_id>:`` when
      ``include_partner_id`` is True and the lead has a ``partner_id``
      attribute or a ``metadata["partner_id"]`` entry.
    """
    if lock_key_fn is not None:
        key = lock_key_fn(lead)
        if key is None or key == "":
            raise ValueError("lock_key_fn returned an empty session lock key")
        return str(key)

    session_id = lead.get_session_id()
    if session_id is None or session_id == "":
        raise ValueError("Cannot build a session lock key: lead has no session id")
    if include_partner_id:
        partner_id = _partner_id_of(lead)
        if partner_id is not None:
            return f"{partner_id}:{session_id}"
    return str(session_id)
