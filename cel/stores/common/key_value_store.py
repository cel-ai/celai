from abc import ABC, abstractmethod


class KeyValueStore(ABC):
    
    @abstractmethod
    def get(self, key, callback=None):
        raise NotImplementedError()

    @abstractmethod
    def set(self, key, value, ttl=None):
        raise NotImplementedError()

    @abstractmethod
    def delete(self, key):
        raise NotImplementedError()
    
    @abstractmethod
    def clear(self):
        raise NotImplementedError()
    
    @abstractmethod
    def get_all(self):
        raise NotImplementedError()



class ListStore(ABC):
    
    @abstractmethod
    def list_append(self, key, value, ttl=None):
        raise NotImplementedError()
    
    @abstractmethod
    def list_clear(self, key):
        raise NotImplementedError()
    
    @abstractmethod
    def list_get(self, key):
        raise NotImplementedError()
    
    @abstractmethod
    def list_get_last(self, key, count: int):
        raise NotImplementedError()

    async def list_trim_last(self, key, count: int, ttl=None):
        """Keep only the last ``count`` elements of the list.

        Implementations should do this atomically, preserve an existing TTL
        and apply ``ttl`` only when the key has none. This fallback is not
        atomic and exists for stores without a native trim.
        """
        if not count or count <= 0:
            await self.list_clear(key)
            return
        msgs = await self.list_get_last(key, count)
        await self.list_clear(key)
        for msg in msgs:
            await self.list_append(key, msg, ttl)
    
