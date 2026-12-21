"""Gateway middlewares.

Each middleware's dependencies (deepgram, geopy, redis...) are imported only when
that middleware is first accessed.
"""
from typing import TYPE_CHECKING

from cel._lazy import lazy_exports

__all__ = [
    "ChatwootAssignmentStore",
    "ChatwootMiddleware",
    "ContactDecodingMiddleware",
    "DeepgramSTTMiddleware",
    "GeodecodingMiddleware",
    "InMemBlackListMiddleware",
    "InMemoryChatwootAssignmentStore",
    "InvitationEntry",
    "InvitationGuardMiddleware",
    "InvitationGuardMiddlewareEvents",
    "Llama3GuardModerationMiddleware",
    "ModMiddlewareEvents",
    "OpenAIEndpointModerationMiddleware",
    "RedisBlackListAsyncMiddleware",
    "RedisBlackListMiddleware",
    "RedisChatwootAssignmentStore",
    "SessionMiddleware",
    "SessionMiddlewareEvents",
]

__getattr__, __dir__ = lazy_exports(__name__, {
    "cel.middlewares.chatwoot.assignment_store": (
        "ChatwootAssignmentStore",
        "InMemoryChatwootAssignmentStore",
        "RedisChatwootAssignmentStore",
    ),
    "cel.middlewares.chatwoot.middleware": ("ChatwootMiddleware",),
    "cel.middlewares.contact_decoding": ("ContactDecodingMiddleware",),
    "cel.middlewares.deepgram_stt": ("DeepgramSTTMiddleware",),
    "cel.middlewares.geodecoding": ("GeodecodingMiddleware",),
    "cel.middlewares.in_mem_blacklist": ("InMemBlackListMiddleware",),
    "cel.middlewares.invitation_guard": (
        "InvitationEntry",
        "InvitationGuardMiddleware",
        "InvitationGuardMiddlewareEvents",
    ),
    "cel.middlewares.moderation.llama3_guard_togetherai": ("Llama3GuardModerationMiddleware",),
    "cel.middlewares.moderation.moderation_events": ("ModMiddlewareEvents",),
    "cel.middlewares.moderation.openai_mod_endpoint": ("OpenAIEndpointModerationMiddleware",),
    "cel.middlewares.redis_blacklist": ("RedisBlackListMiddleware",),
    "cel.middlewares.redis_blacklist_async": ("RedisBlackListAsyncMiddleware",),
    "cel.middlewares.session_middleware": ("SessionMiddleware", "SessionMiddlewareEvents"),
}, globals())

if TYPE_CHECKING:
    from cel.middlewares.chatwoot.assignment_store import ChatwootAssignmentStore as ChatwootAssignmentStore
    from cel.middlewares.chatwoot.assignment_store import InMemoryChatwootAssignmentStore as InMemoryChatwootAssignmentStore
    from cel.middlewares.chatwoot.assignment_store import RedisChatwootAssignmentStore as RedisChatwootAssignmentStore
    from cel.middlewares.chatwoot.middleware import ChatwootMiddleware as ChatwootMiddleware
    from cel.middlewares.contact_decoding import ContactDecodingMiddleware as ContactDecodingMiddleware
    from cel.middlewares.deepgram_stt import DeepgramSTTMiddleware as DeepgramSTTMiddleware
    from cel.middlewares.geodecoding import GeodecodingMiddleware as GeodecodingMiddleware
    from cel.middlewares.in_mem_blacklist import InMemBlackListMiddleware as InMemBlackListMiddleware
    from cel.middlewares.invitation_guard import InvitationEntry as InvitationEntry
    from cel.middlewares.invitation_guard import InvitationGuardMiddleware as InvitationGuardMiddleware
    from cel.middlewares.invitation_guard import InvitationGuardMiddlewareEvents as InvitationGuardMiddlewareEvents
    from cel.middlewares.moderation.llama3_guard_togetherai import (
        Llama3GuardModerationMiddleware as Llama3GuardModerationMiddleware,
    )
    from cel.middlewares.moderation.moderation_events import ModMiddlewareEvents as ModMiddlewareEvents
    from cel.middlewares.moderation.openai_mod_endpoint import (
        OpenAIEndpointModerationMiddleware as OpenAIEndpointModerationMiddleware,
    )
    from cel.middlewares.redis_blacklist import RedisBlackListMiddleware as RedisBlackListMiddleware
    from cel.middlewares.redis_blacklist_async import RedisBlackListAsyncMiddleware as RedisBlackListAsyncMiddleware
    from cel.middlewares.session_middleware import SessionMiddleware as SessionMiddleware
    from cel.middlewares.session_middleware import SessionMiddlewareEvents as SessionMiddlewareEvents
