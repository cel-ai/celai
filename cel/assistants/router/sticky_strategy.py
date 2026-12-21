"""Stateful agent stickiness with explicit handoff (the intent of PR #90, without buffering)."""
from __future__ import annotations

from typing import Any, Optional

from loguru import logger as log

from cel.assistants.router.routing import (
    HANDOFF_REQUEST_KEY,
    RouteDecision,
    RoutingContext,
    find_assistant,
    resolve_selection,
)


def _handoff_target(request: Any) -> tuple:
    if isinstance(request, dict):
        return request.get("assistant"), request.get("reason")
    return request, None


class StickyAgentStrategy:
    """Keep routing to the active agent until an explicit handoff.

    An agent hands off by calling ``request_handoff(...)`` (for example from a
    ``request_transfer`` tool); the next message goes to the requested agent and
    stays there. With no active agent yet, ``initial`` picks one; without
    ``initial`` the strategy abstains.

    Handoffs happen between messages, so the in-flight response always streams
    to the end from the agent that started it.
    """

    def __init__(self, initial: Any = None, *, handoff_key: str = HANDOFF_REQUEST_KEY):
        self.initial = initial
        self.handoff_key = handoff_key

    def _explicit_handoff(self, ctx: RoutingContext) -> Optional[RouteDecision]:
        request = ctx.state.get(self.handoff_key) if ctx.state else None
        if not request:
            return None
        name, reason = _handoff_target(request)
        target = find_assistant(name, ctx.assistants)
        if target is None:
            log.warning(f"StickyAgentStrategy: ignoring handoff to unknown assistant {name!r}")
            return None
        return RouteDecision(assistant=target, confidence=1.0, reason="explicit_handoff",
                             signals={"handoff_reason": reason})

    async def select(self, ctx: RoutingContext) -> Optional[RouteDecision]:
        decision = self._explicit_handoff(ctx)
        if decision is not None:
            return decision
        if ctx.active_agent is not None:
            return RouteDecision(assistant=ctx.active_agent, confidence=1.0, reason="sticky")
        if self.initial is None:
            return None
        return await resolve_selection(self.initial.select(ctx))
