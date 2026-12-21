"""Deterministic routing with a plain sync or async function."""
from __future__ import annotations

import inspect
from typing import Callable, Optional

from cel.assistants.base_assistant import BaseAssistant
from cel.assistants.router.routing import (
    RouteDecision,
    RoutingContext,
    RoutingError,
    find_assistant,
    resolve_selection,
)

SELECTOR_ARGUMENTS = (
    "ctx", "lead", "session_id", "message", "text", "raw_message", "state", "history",
    "assistants", "active_agent", "flow_lock", "last_turn_at", "context_window",
)
_NAMED_KINDS = (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)


def _selector_arguments(ctx: RoutingContext) -> dict:
    return {
        "ctx": ctx,
        "lead": ctx.lead,
        "session_id": ctx.session_id,
        # Legacy LogicRouter selectors received the Message object here.
        "message": ctx.raw_message if ctx.raw_message is not None else ctx.text,
        "text": ctx.text,
        "raw_message": ctx.raw_message,
        "state": ctx.state,
        "history": ctx.history,
        "assistants": ctx.assistants,
        "active_agent": ctx.active_agent,
        "flow_lock": ctx.flow_lock,
        "last_turn_at": ctx.last_turn_at,
        "context_window": ctx.context_window,
    }


class LogicRoutingStrategy:
    """Route with your own function, sync or async.

    The selector declares any of ``ctx``, ``lead``, ``session_id``, ``message``,
    ``text``, ``raw_message``, ``state``, ``history``, ``assistants``,
    ``active_agent``, ``flow_lock``, ``last_turn_at`` and ``context_window`` as
    parameters (positional or keyword-only), or ``**kwargs`` to get them all.
    ``message`` is the incoming ``Message`` (the text when routing ``blend``);
    prefer ``text`` and ``raw_message`` in new code.

    It returns a ``BaseAssistant``, an assistant name, a ``RouteDecision``, or
    None to abstain (so a ``CascadeRoutingStrategy`` tries its next tier).
    Existing ``LogicRouter`` selector functions work unchanged.
    """

    def __init__(self, selector: Callable, *, confidence: Optional[float] = 1.0, reason: str = "logic"):
        if not callable(selector):
            raise TypeError("selector must be a callable")
        self.selector = selector
        self.confidence = confidence
        self.reason = reason
        self._wanted, self._wants_all = self._inspect_selector(selector)

    @staticmethod
    def _inspect_selector(selector: Callable) -> tuple:
        signature = inspect.signature(selector)
        wanted, wants_all = [], False
        for param in signature.parameters.values():
            if param.kind == inspect.Parameter.VAR_KEYWORD:
                wants_all = True
            elif param.kind in _NAMED_KINDS and param.name in SELECTOR_ARGUMENTS:
                wanted.append(param.name)
            elif param.default is inspect.Parameter.empty and param.kind != inspect.Parameter.VAR_POSITIONAL:
                raise TypeError(
                    f"Selector parameter '{param.name}' has no default and is not one of: {', '.join(SELECTOR_ARGUMENTS)}"
                )
        return tuple(wanted), wants_all

    def build_kwargs(self, ctx: RoutingContext) -> dict:
        available = _selector_arguments(ctx)
        if self._wants_all:
            return available
        return {name: available[name] for name in self._wanted}

    async def select(self, ctx: RoutingContext) -> Optional[RouteDecision]:
        result = await resolve_selection(self.selector(**self.build_kwargs(ctx)))
        return self.to_decision(result, ctx)

    def to_decision(self, result, ctx: RoutingContext) -> Optional[RouteDecision]:
        if result is None or isinstance(result, RouteDecision):
            return result
        if isinstance(result, BaseAssistant):
            return RouteDecision(assistant=result, confidence=self.confidence, reason=self.reason)
        if isinstance(result, str):
            assistant = find_assistant(result, ctx.assistants)
            if assistant is None:
                raise RoutingError(f"Selector returned unknown assistant name: {result!r}")
            return RouteDecision(assistant=assistant, confidence=self.confidence, reason=self.reason)
        raise RoutingError(
            f"Selector must return a BaseAssistant, an assistant name, a RouteDecision or None, got {type(result).__name__}"
        )
