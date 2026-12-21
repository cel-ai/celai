"""Ordered chains of strategies, and the always-deciding fallback tier."""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import Any, Optional

from loguru import logger as log

from cel.assistants.router.routing import (
    NoRouteError,
    RouteDecision,
    RoutingContext,
    resolve_selection,
)


def strategy_name(strategy: Any) -> str:
    return type(strategy).__name__


@dataclass
class CascadeRoutingStrategy:
    """Ordered chain of strategies with fall-through semantics.

    Each tier returns a ``RouteDecision`` or abstains (None) to fall through to
    the next. A tier that raises is skipped (logged) unless
    ``skip_failed_tiers`` is False. When every tier abstains, ``NoRouteError``
    is raised; end the chain with ``FallbackRoutingStrategy`` to always decide.

    Recommended order: hard deterministic rules (``LogicRoutingStrategy``), then
    a fast decision model (``DecisionModelRoutingStrategy``), then a fallback.
    The winning decision's ``signals`` record ``cascade_tier`` and ``strategy``.
    """
    tiers: list
    skip_failed_tiers: bool = True

    def __post_init__(self):
        if not self.tiers:
            raise ValueError("CascadeRoutingStrategy needs at least one tier")

    async def _try_tier(self, index: int, strategy: Any, ctx: RoutingContext) -> Optional[RouteDecision]:
        try:
            return await resolve_selection(strategy.select(ctx))
        except Exception as e:
            if not self.skip_failed_tiers:
                raise
            log.warning(f"CascadeRoutingStrategy: tier {index} ({strategy_name(strategy)}) failed, "
                        f"falling through: {type(e).__name__}: {e}")
            return None

    async def select(self, ctx: RoutingContext) -> RouteDecision:
        for index, strategy in enumerate(self.tiers):
            decision = await self._try_tier(index, strategy, ctx)
            if decision is not None:
                signals = {**(decision.signals or {}), "cascade_tier": index, "strategy": strategy_name(strategy)}
                return dataclasses.replace(decision, signals=signals)
        raise NoRouteError("All tiers abstained")


class FallbackRoutingStrategy:
    """Always decides: the active agent when there is one (and
    ``prefer_active_agent``), otherwise ``default_assistant``."""

    def __init__(self, default_assistant: Any, *, prefer_active_agent: bool = True):
        if default_assistant is None:
            raise ValueError("FallbackRoutingStrategy needs a default assistant")
        self.default_assistant = default_assistant
        self.prefer_active_agent = prefer_active_agent

    async def select(self, ctx: RoutingContext) -> RouteDecision:
        if self.prefer_active_agent and ctx.active_agent is not None:
            return RouteDecision(assistant=ctx.active_agent, reason="stay_on_active_agent")
        return RouteDecision(assistant=self.default_assistant, reason="default")
