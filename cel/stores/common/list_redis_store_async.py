import json
from redis import asyncio as aioredis
from cel.stores.common.key_value_store import ListStore

Redis = aioredis.Redis

class ListRedisStoreAsync(ListStore):

    def __init__(self, redis: str | Redis, key_prefix="", ttl=60):
        """Redis list store.

        key_prefix defaults to empty. RedisHistoryProviderAsync.get_key already
        namespaces history as ``h:<sessionId>``. A second default ``h:`` here
        produced keys ``h:h:whatsapp:...``. Pass key_prefix to add one.
        """
        self.redis_client = redis if isinstance(redis, Redis) else aioredis.from_url(redis)
        self.key_prefix = key_prefix
        self.ttl = ttl

    def _redis_key(self, key: str) -> str:
        if not self.key_prefix:
            return key
        return f"{self.key_prefix}:{key}"

    async def list_append(self, key, entry, ttl=None):
        key = self._redis_key(key)
        value = json.dumps(entry)
        async with self.redis_client.pipeline(transaction=True) as pipe:
            pipe.rpush(key, value)
            if ttl:
                pipe.expire(key, ttl)
            await pipe.execute()

    async def list_clear(self, key):
        key = self._redis_key(key)
        await self.redis_client.delete(key)

    async def list_get(self, key):
        key = self._redis_key(key)
        l = await self.redis_client.lrange(key, 0, -1)
        # decode
        return [json.loads(v) for v in l]

    async def list_get_last(self, key, count: int):
        key = self._redis_key(key)
        l = await self.redis_client.lrange(key, -count, -1)
        # decode
        return [json.loads(v) for v in l]

    async def list_trim_last(self, key, count: int, ttl=None):
        """Atomically keep the last ``count`` elements using LTRIM.

        An existing TTL is preserved. ``ttl`` is only applied when the key
        has no expiration. ``count <= 0`` deletes the list.
        """
        if not count or count <= 0:
            await self.list_clear(key)
            return
        key = self._redis_key(key)
        async with self.redis_client.pipeline(transaction=True) as pipe:
            pipe.ltrim(key, -count, -1)
            pipe.ttl(key)
            _, remaining_ttl = await pipe.execute()
        # TTL returns -1 for a key without expiration and -2 for a missing key.
        if ttl and remaining_ttl == -1:
            await self.redis_client.expire(key, ttl)
