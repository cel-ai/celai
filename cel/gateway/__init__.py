from typing import TYPE_CHECKING

from cel._lazy import lazy_exports

__all__ = [
    "BaseSessionLockProvider",
    "InMemorySessionLockProvider",
    "RedisSessionLockProvider",
    "SessionLockError",
    "SessionLockHandle",
    "SessionLockTimeoutError",
    "build_session_lock_key",
]

__getattr__, __dir__ = lazy_exports(__name__, {
    "cel.gateway.session_lock": (
        "BaseSessionLockProvider",
        "InMemorySessionLockProvider",
        "RedisSessionLockProvider",
        "SessionLockError",
        "SessionLockHandle",
        "SessionLockTimeoutError",
        "build_session_lock_key",
    ),
}, globals())

if TYPE_CHECKING:
    from cel.gateway.session_lock import BaseSessionLockProvider as BaseSessionLockProvider
    from cel.gateway.session_lock import InMemorySessionLockProvider as InMemorySessionLockProvider
    from cel.gateway.session_lock import RedisSessionLockProvider as RedisSessionLockProvider
    from cel.gateway.session_lock import SessionLockError as SessionLockError
    from cel.gateway.session_lock import SessionLockHandle as SessionLockHandle
    from cel.gateway.session_lock import SessionLockTimeoutError as SessionLockTimeoutError
    from cel.gateway.session_lock import build_session_lock_key as build_session_lock_key
