from abc import ABC
import inspect
from typing import Any, Callable, Optional
from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse
import json
import shortuuid
from dataclasses import dataclass
from redis.exceptions import ResponseError
from cel.gateway.model.conversation_lead import ConversationLead
from loguru import logger as log

from cel.gateway.model.message_gateway_context import MessageGatewayContext
from .utils import decode_jwt, generate_encryption_key, generate_link, generate_secret_key


DEFAULT_CALLBACK_KEY_PREFIX = "cel:callbacks"

# GETDEL needs Redis >= 6.2. This script is the atomic equivalent for older servers.
_GETDEL_SCRIPT = """
local value = redis.call("GET", KEYS[1])
if value then
    redis.call("DEL", KEYS[1])
end
return value
"""


@dataclass
class CallbackEntry(ABC):
    handler: callable
    redirect_url: str = None
    single_use: bool = True
    handler_name: str = None


async def _resolve(result):
    if inspect.isawaitable(result):
        return await result
    return result


def _run_without_loop(coro):
    """Run a coroutine that never suspends, such as the Redis helpers below with a
    synchronous client (every ``_resolve`` returns immediately)."""
    try:
        coro.send(None)
    except StopIteration as stop:
        return stop.value
    coro.close()
    raise RuntimeError("Coroutine suspended: an async Redis client requires the async API")


class HttpCallbackProvider(ABC):
    """Creates one-shot (or multi-use) HTTP callback links bound to a lead.

    A link carries an encrypted JWT with the lead and a callback id. When the
    link is called, the handler registered for that callback id runs with the
    lead and the request params.

    Storage:
        - Without ``redis`` (default) callbacks live in process memory, so the
          link only works on the process that created it. Any callable,
          including closures, can be used as handler.
        - With ``redis`` (``redis.Redis`` or ``redis.asyncio.Redis``) callbacks
          are stored under ``<key_prefix>:<namespace>:callback:<id>`` with the
          link TTL, so any pod sharing that Redis can serve the link. Only the
          handler *name* is stored: handlers must be registered by name on
          every pod (``register_handler`` / ``@provider.handler``). Single-use
          callbacks are claimed atomically with ``GETDEL``.

    For a link to work across pods, every pod must also share ``secret_key``
    and ``encryption_key``; the defaults are random per process.

    With an async Redis client use ``acreate_callback``, ``aremove_callback``
    and ``aremove_callback_by_id``: the synchronous methods raise ``TypeError``.

    Args:
        endpoint: Route path of the callback endpoint.
        http_verb: "GET" or "POST".
        secret_key: Key that signs the JWT. Random per process by default.
        encryption_key: Key that encrypts the JWT (bytes, or str encoded as
            UTF-8, at most 32 bytes). Random per process by default.
        redis: Optional sync or async Redis client that stores the callbacks.
        key_prefix: Prefix of every Redis key.
        namespace: Optional namespace (tenant/partner) added after the prefix.
        named_handlers: Initial ``{name: handler}`` registry.
    """

    def __init__(self,
                 endpoint: str = "callback",
                 http_verb: str = "GET",
                 secret_key: str = None,
                 encryption_key: bytes | str = None,
                 redis: Any = None,
                 key_prefix: str = DEFAULT_CALLBACK_KEY_PREFIX,
                 namespace: str = "",
                 named_handlers: Optional[dict[str, Callable]] = None,
                ):

        self.endpoint = endpoint
        self.external_url = None
        if redis is not None and (not secret_key or not encryption_key):
            log.warning("HttpCallbackProvider uses Redis but secret_key or encryption_key is not set: "
                        "the random per-process keys make links unusable on other pods")
        self.secret_key = secret_key or generate_secret_key()
        if isinstance(encryption_key, str):
            encryption_key = encryption_key.encode("utf-8")
        self.encryption_key = encryption_key or generate_encryption_key()

        if http_verb.upper() not in ["GET", "POST"]:
            raise ValueError("HTTP Verb must be GET or POST")

        self.http_verb = http_verb

        # In-memory callbacks (used when redis is None), by callback id.
        self.handlers = {}

        self.redis = redis
        self.key_prefix = key_prefix or ""
        self.namespace = namespace or ""
        self._redis_is_async = redis is not None and \
            inspect.iscoroutinefunction(getattr(redis, "execute_command", None))
        self._getdel_supported = True
        self._getdel_script = None

        self.named_handlers: dict[str, Callable] = {}
        for name, handler in (named_handlers or {}).items():
            self.register_handler(name, handler)

    # --- named handlers ---------------------------------------------------------

    def register_handler(self, name: str, handler: Callable) -> Callable:
        """Register ``handler`` under ``name``. Register the same names on every pod."""
        if not isinstance(name, str) or not name:
            raise ValueError("Handler name must be a non-empty string")
        if not callable(handler):
            raise ValueError("Handler must be callable")
        current = self.named_handlers.get(name)
        if current is not None and current != handler:
            raise ValueError(f"A different handler is already registered as '{name}'")
        self.named_handlers[name] = handler
        return handler

    def unregister_handler(self, name: str) -> bool:
        return self.named_handlers.pop(name, None) is not None

    def handler(self, name: str = None):
        """Decorator form of ``register_handler``. The name defaults to
        ``<module>.<qualname>`` of the function."""
        def decorator(fn: Callable) -> Callable:
            return self.register_handler(name or f"{fn.__module__}.{fn.__qualname__}", fn)
        return decorator

    def _handler_name_of(self, handler: Callable | str) -> Optional[str]:
        if isinstance(handler, str):
            if handler not in self.named_handlers:
                raise ValueError(f"Handler '{handler}' is not registered")
            return handler
        for name, registered in self.named_handlers.items():
            if registered == handler:
                return name
        return None

    # --- redis helpers ----------------------------------------------------------

    def _key(self, *parts: str) -> str:
        return ":".join(p for p in (self.key_prefix, self.namespace, *parts) if p)

    def _callback_key(self, callback_id: str) -> str:
        return self._key("callback", callback_id)

    def _handler_index_key(self, handler_name: str) -> str:
        return self._key("handler", handler_name)

    def _require_sync_client(self, method: str):
        if self._redis_is_async:
            raise TypeError(f"HttpCallbackProvider uses an async Redis client: use 'a{method}' instead of '{method}'")

    async def _getdel(self, key: str):
        if self._getdel_supported:
            try:
                return await _resolve(self.redis.getdel(key))
            except ResponseError as e:
                if "unknown command" not in str(e).lower():
                    raise
                log.warning("Redis server has no GETDEL (< 6.2), claiming callbacks with a Lua script")
                self._getdel_supported = False
        if self._getdel_script is None:
            self._getdel_script = self.redis.register_script(_GETDEL_SCRIPT)
        return await _resolve(self._getdel_script(keys=[key]))

    async def _redis_store(self, callback_id: str, entry: CallbackEntry, ttl: int):
        record = json.dumps({
            "handler": entry.handler_name,
            "redirect_url": entry.redirect_url,
            "single_use": entry.single_use,
        })
        await _resolve(self.redis.set(self._callback_key(callback_id), record, ex=ttl))
        index_key = self._handler_index_key(entry.handler_name)
        await _resolve(self.redis.sadd(index_key, callback_id))
        # The index must outlive its longest-lived callback.
        if await _resolve(self.redis.ttl(index_key)) < ttl:
            await _resolve(self.redis.expire(index_key, ttl))

    async def _redis_load(self, callback_id: str) -> Optional[CallbackEntry]:
        raw = await _resolve(self.redis.get(self._callback_key(callback_id)))
        if raw is None:
            return None
        record = json.loads(raw)
        name = record.get("handler")
        return CallbackEntry(handler=self.named_handlers.get(name),
                             redirect_url=record.get("redirect_url"),
                             single_use=bool(record.get("single_use", True)),
                             handler_name=name)

    async def _redis_claim(self, callback_id: str, handler_name: str) -> bool:
        claimed = await self._getdel(self._callback_key(callback_id)) is not None
        if claimed:
            await _resolve(self.redis.srem(self._handler_index_key(handler_name), callback_id))
        return claimed

    async def _redis_remove_handler(self, handler_name: str) -> bool:
        index_key = self._handler_index_key(handler_name)
        callback_ids = await _resolve(self.redis.smembers(index_key)) or set()
        keys = [self._callback_key(cid.decode() if isinstance(cid, bytes) else cid) for cid in callback_ids]
        removed = await _resolve(self.redis.delete(*keys)) if keys else 0
        await _resolve(self.redis.delete(index_key))
        log.debug(f"remove_callback: removed={removed} callback(s)")
        return removed > 0

    async def _redis_remove_id(self, callback_id: str) -> bool:
        raw = await self._getdel(self._callback_key(callback_id))
        if raw is None:
            return False
        name = json.loads(raw).get("handler")
        if name:
            await _resolve(self.redis.srem(self._handler_index_key(name), callback_id))
        return True

    # --- callback endpoint ------------------------------------------------------

    async def _load_entry(self, handler_id: str) -> CallbackEntry:
        if self.redis is not None:
            entry = await self._redis_load(handler_id)
        else:
            entry = self.handlers.get(handler_id)

        if not entry or not isinstance(entry, CallbackEntry):
            raise HTTPException(status_code=401, detail="Handler not found")
        if entry.handler is None:
            log.error(f"Callback handler '{entry.handler_name}' is not registered on this process")
            raise HTTPException(status_code=401, detail="Handler not found")
        return entry

    async def _request_params(self, request: Request) -> dict:
        params_dict = dict(request.query_params)
        if self.http_verb.upper() == "POST":
            body = await request.body()
            try:
                params_dict.update(json.loads(body))
            except Exception as e:
                log.error(f"Error parsing body: {e}")
                raise HTTPException(status_code=401, detail="Error parsing body")
        return params_dict

    async def _claim(self, handler_id: str, entry: CallbackEntry) -> bool:
        if self.redis is not None:
            return await self._redis_claim(handler_id, entry.handler_name)
        return self.handlers.pop(handler_id, None) is not None

    async def _handle_callback(self, 
                                token: str,  
                                request: Request):
        
        if not token:
            raise HTTPException(status_code=401, detail="Token not found")
        
        try:
            #  Decode token
            json_data = decode_jwt(token, self.secret_key, self.encryption_key)
            json_lead = json_data.get("lead")
            lead = ConversationLead.deserialize(json_lead)
            log.debug(f"Decoded lead: {lead}")
            
            handler_id = json_data.get("handler_id")
            entry = await self._load_entry(handler_id)
            handler = entry.handler
            params_dict = await self._request_params(request)

            # Claim the callback before running the handler, atomically (dict.pop
            # in memory, GETDEL in Redis), so two concurrent requests with the same
            # token, on the same pod or not, cannot both run the handler.
            if entry.single_use and not await self._claim(handler_id, entry):
                raise HTTPException(status_code=401, detail="Handler not found")

            try:
                # handler is coroutine function?
                if inspect.iscoroutinefunction(handler):
                    res = await handler(lead, params_dict)
                else:
                    res = handler(lead, params_dict)
            except Exception as e:
                log.error(f"Error calling handler with lead: {lead}: {e}")
                raise HTTPException(status_code=401, detail="Error calling handler")

            if entry.redirect_url:
                log.debug(f"Redirecting to lead: {lead} to {entry.redirect_url}")
                return RedirectResponse(url=entry.redirect_url)

            if res:
                log.debug(f"Handler response: {res}")
                return res

            return {
                "status": "ok"
            }

        except HTTPException:
            raise
        except Exception as e:
            log.error(f"Error processing callback: {e}")
            raise HTTPException(status_code=401, detail="Error processing callback")

    

    def setup(self, ctx: MessageGatewayContext):
        log.debug("Setting up Http Callback Manager")
        self.external_url = ctx.webhook_url
        app = ctx.app

        if self.http_verb.upper() == "GET":
            app.get("/" + self.endpoint + "/{token}")(self._handle_callback)
            
        if self.http_verb.upper() == "POST":
            app.post("/" + self.endpoint + "/{token}")(self._handle_callback)

    # --- create / remove --------------------------------------------------------

    def _new_callback(self, lead: ConversationLead, handler: Callable | str, ttl: int,
                      redirect_url: str, single_use: bool) -> tuple[str, str, CallbackEntry]:
        assert isinstance(lead, ConversationLead), "Lead must be a ConversationLead object"
        assert self.external_url, "External URL must be set"
        assert isinstance(ttl, int) and ttl > 0, "ttl must be a positive number of seconds"

        handler_name = self._handler_name_of(handler)
        if self.redis is not None and handler_name is None:
            raise ValueError("Callbacks stored in Redis need a named handler: register it on every pod with "
                             "register_handler(name, handler) or @provider.handler(), then pass the handler "
                             "or its name")
        if isinstance(handler, str):
            handler = self.named_handlers[handler]
        assert callable(handler), "handler must be callable or the name of a registered handler"

        # A fresh id per callback: id(handler) collides when the same handler is
        # registered for two leads, and CPython can hand the same id() to a new
        # object once the original handler is garbage collected.
        callback_id = shortuuid.uuid()
        data = {
            "lead": ConversationLead.serialize(lead),
            "handler_id": callback_id
        }
    
        link = generate_link(
            base_url=self.external_url + "/" + self.endpoint,
            secret_key=self.secret_key,
            encryption_key=self.encryption_key,
            data=data,
            ttl=ttl
        )
        entry = CallbackEntry(
            redirect_url=redirect_url,
            handler=handler,
            single_use=single_use,
            handler_name=handler_name,
        )
        log.debug(f"Generated link: {link}")
        return callback_id, link, entry

    def create_callback(self, lead: ConversationLead, handler: Callable | str, ttl: int = 180,
                        redirect_url: str = None, single_use: bool = True):
        """ Create a callback link for a lead.

        ``handler`` is a callable ``(lead, params)`` or the name of a registered
        handler. With Redis it must be registered by name.
        """
        self._require_sync_client("create_callback")
        callback_id, link, entry = self._new_callback(lead, handler, ttl, redirect_url, single_use)
        if self.redis is not None:
            _run_without_loop(self._redis_store(callback_id, entry, ttl))
        else:
            self.handlers[callback_id] = entry
        return link

    async def acreate_callback(self, lead: ConversationLead, handler: Callable | str, ttl: int = 180,
                               redirect_url: str = None, single_use: bool = True):
        """Async ``create_callback``, works with every storage backend."""
        callback_id, link, entry = self._new_callback(lead, handler, ttl, redirect_url, single_use)
        if self.redis is not None:
            await self._redis_store(callback_id, entry, ttl)
        else:
            self.handlers[callback_id] = entry
        return link

    def _remove_in_memory(self, handler: Callable | str) -> bool:
        name = handler if isinstance(handler, str) else None
        callback_ids = [cid for cid, entry in self.handlers.items()
                        if entry.handler is handler or (name is not None and entry.handler_name == name)]
        for callback_id in callback_ids:
            self.handlers.pop(callback_id, None)
        log.debug(f"remove_callback: removed={len(callback_ids)} callback(s)")
        return bool(callback_ids)

    def remove_callback(self, handler: Callable | str) -> bool:
        """Cancels every callback registered for this handler reference (or
        handler name), preventing future execution.
        Returns True if at least one callback existed and was removed, False otherwise.
        """
        self._require_sync_client("remove_callback")
        if self.redis is None:
            return self._remove_in_memory(handler)
        name = handler if isinstance(handler, str) else self._handler_name_of(handler)
        if name is None:
            return False
        return _run_without_loop(self._redis_remove_handler(name))

    async def aremove_callback(self, handler: Callable | str) -> bool:
        """Async ``remove_callback``, works with every storage backend."""
        if self.redis is None:
            return self._remove_in_memory(handler)
        name = handler if isinstance(handler, str) else self._handler_name_of(handler)
        if name is None:
            return False
        return await self._redis_remove_handler(name)

    def remove_callback_by_id(self, callback_id: str) -> bool:
        """Cancels a single registered callback by its id.
        Returns True if the callback existed and was removed, False otherwise.
        """
        self._require_sync_client("remove_callback_by_id")
        if self.redis is not None:
            removed = _run_without_loop(self._redis_remove_id(callback_id))
        else:
            removed = self.handlers.pop(callback_id, None) is not None
        log.debug(f"remove_callback_by_id: handler_id={callback_id}, removed={removed}")
        return removed

    async def aremove_callback_by_id(self, callback_id: str) -> bool:
        """Async ``remove_callback_by_id``, works with every storage backend."""
        if self.redis is not None:
            return await self._redis_remove_id(callback_id)
        return self.handlers.pop(callback_id, None) is not None
