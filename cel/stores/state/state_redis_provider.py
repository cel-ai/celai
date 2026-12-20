import asyncio
import json
import re
from redis import Redis
from redis.asyncio import Redis as AsyncRedis
from loguru import logger as log
from cel.stores.state.base_state_provider import BaseChatStateProvider

DEFAULT_TTL_SECONDS = 30 * 24 * 60 * 60
SCAN_BATCH_SIZE = 500

_GLOB_SPECIAL_CHARS = re.compile(r"([\\*?\[\]])")


def _escape_glob(value: str) -> str:
    return _GLOB_SPECIAL_CHARS.sub(r"\\\1", value)


class RedisChatStateProvider(BaseChatStateProvider):

    def __init__(self,
                 redis: str | Redis | AsyncRedis,
                 key_prefix: str = "s",
                 default_ttl: int | None = DEFAULT_TTL_SECONDS):
        """Redis backed chat state provider.

        :param redis: Redis connection url or client (sync or async)
        :param key_prefix: Prefix for the state keys
        :param default_ttl: Expiration in seconds applied on every write that
            does not pass an explicit TTL. Defaults to 30 days. Pass None to
            keep state forever.
        """
        super().__init__()
        log.debug("Create: RedisChatStateProvider")
        self.client = AsyncRedis.from_url(redis) if isinstance(redis, str) else redis
        self.is_async = isinstance(self.client, AsyncRedis)
        if not self.is_async:
            log.warning(
                "RedisChatStateProvider received a synchronous Redis client. "
                "Its commands are offloaded to a worker thread to keep the event "
                "loop free. Pass a redis.asyncio.Redis client or a connection url."
            )
        self.prefix = key_prefix
        self.default_ttl = default_ttl

    async def _run(self, command, *args, **kwargs):
        """Await async redis commands and offload synchronous ones to a thread.

        Every caller of this provider runs on the gateway event loop, so a
        blocking redis round trip stalls every other conversation in flight.
        """
        if self.is_async:
            return await command(*args, **kwargs)
        return await asyncio.to_thread(command, *args, **kwargs)

    def _resolve_ttl(self, ttl):
        return self.default_ttl if ttl is None else ttl

    def get_key(self, sessionId):
        return f"{self.prefix}:{sessionId}"
        
    async def set_key_value(self, sessionId: str, key: str, value, ttl_in_seconds=None):
        hash_key = self.get_key(sessionId)
        ttl = self._resolve_ttl(ttl_in_seconds)
        await self._run(self.client.hset, hash_key, key, json.dumps(value))
        if ttl:
            await self._run(self.client.expire, hash_key, ttl)

    async def get_key_value(self, sessionId: str, key: str):
        hash_key = self.get_key(sessionId)
        value = await self._run(self.client.hget, hash_key, key)
        if not value:
            return None
        return json.loads(value)

    async def clear_store(self, sessionId: str):
        hash_key = self.get_key(sessionId)
        await self._run(self.client.delete, hash_key)

    async def clear_all_stores(self):
        # KEYS blocks Redis's single thread for the whole keyspace walk.
        # SCAN pages through it and UNLINK frees memory off the main thread.
        # Some backends (fakeredis) skip keys when the keyspace shrinks during a
        # scan, so passes repeat until one finds nothing left to unlink.
        pattern = f"{_escape_glob(self.prefix)}:*"
        while await self._unlink_scan_pass(pattern):
            pass

    async def _unlink_scan_pass(self, pattern: str) -> int:
        unlinked = 0
        cursor = 0
        while True:
            cursor, keys = await self._run(
                self.client.scan, cursor=cursor, match=pattern, count=SCAN_BATCH_SIZE
            )
            if keys:
                await self._run(self.client.unlink, *keys)
                unlinked += len(keys)
            if int(cursor) == 0:
                return unlinked

    async def get_store(self, sessionId: str):
        hash_key = self.get_key(sessionId)
        store = await self._run(self.client.hgetall, hash_key)
        if not store:
            return None
        s = {k.decode('utf-8'): json.loads(store[k]) for k in store}
        return s


    async def set_store(self, sessionId: str, store, ttl=None):
        hash_key = self.get_key(sessionId)
        ttl = self._resolve_ttl(ttl)
        if not store:
            return
        mapping = {key: json.dumps(store[key]) for key in store}
        await self._run(self.client.hset, hash_key, mapping=mapping)
        if ttl:
            await self._run(self.client.expire, hash_key, ttl)
