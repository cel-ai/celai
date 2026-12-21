"""Chat state and history stores (in-memory and Redis), plus the store primitives they build on."""
from typing import TYPE_CHECKING

from cel._lazy import lazy_exports

__all__ = [
    "AsyncMemRedisCacheAside",
    "BaseChatStateProvider",
    "BaseHistoryProvider",
    "InMemoryHistoryProvider",
    "InMemoryStateProvider",
    "KeyValueStore",
    "ListRedisStoreAsync",
    "ListStore",
    "MemoryCache",
    "RedisChatStateProvider",
    "RedisHistoryProviderAsync",
]

__getattr__, __dir__ = lazy_exports(__name__, {
    "cel.stores.common.async_cache_aside_redis": ("AsyncMemRedisCacheAside",),
    "cel.stores.common.key_value_store": ("KeyValueStore", "ListStore"),
    "cel.stores.common.list_redis_store_async": ("ListRedisStoreAsync",),
    "cel.stores.common.memory_cache": ("MemoryCache",),
    "cel.stores.history.base_history_provider": ("BaseHistoryProvider",),
    "cel.stores.history.history_inmemory_provider": ("InMemoryHistoryProvider",),
    "cel.stores.history.history_redis_provider_async": ("RedisHistoryProviderAsync",),
    "cel.stores.state.base_state_provider": ("BaseChatStateProvider",),
    "cel.stores.state.state_inmemory_provider": ("InMemoryStateProvider",),
    "cel.stores.state.state_redis_provider": ("RedisChatStateProvider",),
}, globals())

if TYPE_CHECKING:
    from cel.stores.common.async_cache_aside_redis import AsyncMemRedisCacheAside as AsyncMemRedisCacheAside
    from cel.stores.common.key_value_store import KeyValueStore as KeyValueStore
    from cel.stores.common.key_value_store import ListStore as ListStore
    from cel.stores.common.list_redis_store_async import ListRedisStoreAsync as ListRedisStoreAsync
    from cel.stores.common.memory_cache import MemoryCache as MemoryCache
    from cel.stores.history.base_history_provider import BaseHistoryProvider as BaseHistoryProvider
    from cel.stores.history.history_inmemory_provider import InMemoryHistoryProvider as InMemoryHistoryProvider
    from cel.stores.history.history_redis_provider_async import RedisHistoryProviderAsync as RedisHistoryProviderAsync
    from cel.stores.state.base_state_provider import BaseChatStateProvider as BaseChatStateProvider
    from cel.stores.state.state_inmemory_provider import InMemoryStateProvider as InMemoryStateProvider
    from cel.stores.state.state_redis_provider import RedisChatStateProvider as RedisChatStateProvider
