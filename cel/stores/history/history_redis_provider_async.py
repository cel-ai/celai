import json
from loguru import logger as log
from cel.stores.common.key_value_store import ListStore
from cel.stores.history.base_history_provider import BaseHistoryProvider

DEFAULT_TTL_SECONDS = 30 * 24 * 60 * 60


class RedisHistoryProviderAsync(BaseHistoryProvider):

    def __init__(self, store: ListStore, key_prefix: str = "h", ttl: int | None = DEFAULT_TTL_SECONDS):
        """ Create a new RedisHistoryProviderAsync instance.
        :param store: Redis store
        :param key_prefix: Prefix for the keys
        :param ttl: Time to live in seconds for history, applied on every write
            that does not pass an explicit TTL. Defaults to 30 days. Pass None
            to keep history forever.
        """
        log.debug("Create: RedisHistoryProviderAsync")
        self.store = store
        self.key_prefix = key_prefix
        self.ttl = ttl

    def get_key(self, sessionId: str):
        return f"{self.key_prefix}:{sessionId}"

    async def append_to_history(self, sessionId: str, entry, metadata=None, ttl=None):
        key = self.get_key(sessionId)
        value = json.dumps(entry)
        await self.store.list_append(key, value, self.ttl if ttl is None else ttl)


    async def get_history(self, sessionId: str):
        key = self.get_key(sessionId)
        values = await self.store.list_get(key)
        res = [json.loads(v) for v in values]
        # remove None elements
        res = [r for r in res if r]
        return res
        

    async def clear_history(self, sessionId: str, keep_last_messages=None):
        key = self.get_key(sessionId)
        if keep_last_messages and keep_last_messages > 0:
            await self.store.list_trim_last(key, keep_last_messages, self.ttl)
        else:
            await self.store.list_clear(key)


    async def get_last_messages(self, sessionId: str, count):
        key = self.get_key(sessionId)
        history = await self.store.list_get_last(key, count)
        return [json.loads(h) for h in history]

    async def close_conversation(self, sessionId: str):
        raise NotImplementedError("Method not implemented.")
