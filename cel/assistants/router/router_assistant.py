"""Unified dispatch for multi-assistant routing (ADR-0001).

``RouterAssistant`` asks a ``RoutingStrategy`` which assistant handles each
message, then dispatches to it: shared stores, event forwarding, streaming
pass-through, client commands, validation, fallback and routing state.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any, Callable, Optional, Union

from loguru import logger as log

from cel.assistants.base_assistant import BaseAssistant
from cel.assistants.router.logic_strategy import LogicRoutingStrategy
from cel.assistants.router.routing import (
    ACTIVE_AGENT_KEY,
    DEFAULT_CONTEXT_TURNS,
    FLOW_LOCK_KEY,
    FLOW_STATE_KEY,
    HANDOFF_CONTEXT_KEY,
    HANDOFF_REQUEST_KEY,
    LAST_TURN_AT_KEY,
    NoRouteError,
    RouteDecision,
    RoutingContext,
    RoutingStrategy,
    build_context_window,
    find_assistant,
    request_handoff,
    resolve_selection,
)
from cel.gateway.model.conversation_lead import ConversationLead
from cel.gateway.model.message import Message
from cel.stores.history.base_history_provider import BaseHistoryProvider
from cel.stores.state.base_state_provider import BaseChatStateProvider

PROMPT_CHUNK_SIZE = 250


def _parse_timestamp(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _prompt_text(assistant: BaseAssistant) -> str:
    prompt = getattr(assistant, "prompt", None)
    text = getattr(prompt, "prompt", prompt)
    return text if isinstance(text, str) else ""


def _coerce_strategy(strategy: Union[RoutingStrategy, Callable]) -> RoutingStrategy:
    if isinstance(strategy, RoutingStrategy):
        return strategy
    if callable(strategy):
        return LogicRoutingStrategy(strategy)
    raise TypeError("strategy must implement RoutingStrategy (async select(ctx)) or be a selector callable")


class RouterAssistant(BaseAssistant):
    """An assistant made of assistants: a strategy selects, the router dispatches.

    Args:
        assistants: Assistants to route between. They are made to share the
            router's ``state_store`` and ``history_store``.
        strategy: A ``RoutingStrategy``, or a selector function (wrapped in
            ``LogicRoutingStrategy``).
        fallback_assistant: One of ``assistants``. Used when the strategy fails,
            abstains, returns an invalid decision, or a confidence below
            ``min_confidence``. Without it those cases raise ``NoRouteError``
            (low confidence keeps the decision).
        min_confidence: Decisions with a lower ``confidence`` go to the fallback.
        forward_message_events: Fire the selected assistant's ``message`` event
            handler before it answers (honoring ``disable_ai_response``).
        context_turns: Turns of history in ``RoutingContext.context_window``.
        session_timeout: Seconds without messages after which the active agent
            and flow lock are forgotten.
        park_locked_flows: On a switch away from an agent holding a flow lock,
            park its flow in ``handoff_context`` and release the lock.
        track_routing_state: Persist ``active_agent`` and ``last_turn_at`` in
            the session state. Without it routing is stateless.

    Register a ``route`` event handler (``@router.event("route")``) to observe
    every decision; it receives the decision as ``data``.
    """

    ROUTE_EVENT = "route"

    def __init__(self,
                 assistants: list[BaseAssistant],
                 strategy: Union[RoutingStrategy, Callable],
                 *,
                 name: str = "Router Assistant",
                 description: str = "Routes each message to the most suitable assistant",
                 history_store: BaseHistoryProvider = None,
                 state_store: BaseChatStateProvider = None,
                 fallback_assistant: Optional[BaseAssistant] = None,
                 min_confidence: Optional[float] = None,
                 forward_message_events: bool = True,
                 context_turns: int = DEFAULT_CONTEXT_TURNS,
                 session_timeout: Optional[float] = None,
                 park_locked_flows: bool = True,
                 track_routing_state: bool = True):
        super().__init__(name=name, description=description, history_store=history_store, state_store=state_store)
        self._validate_assistants(assistants, fallback_assistant, min_confidence)
        self._assistants = list(assistants)
        self.strategy = _coerce_strategy(strategy)
        self.fallback_assistant = fallback_assistant
        self.min_confidence = min_confidence
        self.forward_message_events = forward_message_events
        self.context_turns = context_turns
        self.session_timeout = session_timeout
        self.park_locked_flows = park_locked_flows
        self.track_routing_state = track_routing_state
        self._share_stores()
        log.debug(f"{self.name}: routing between {[a.name for a in self._assistants]} "
                  f"with {type(self.strategy).__name__}")

    @staticmethod
    def _validate_assistants(assistants, fallback_assistant, min_confidence) -> None:
        if not assistants:
            raise ValueError("At least one assistant is required")
        for assistant in assistants:
            if not isinstance(assistant, BaseAssistant):
                raise TypeError(f"Assistants must be BaseAssistant instances, got {type(assistant).__name__}")
        if fallback_assistant is not None and not any(fallback_assistant is a for a in assistants):
            raise ValueError("fallback_assistant must be one of the router's assistants")
        if min_confidence is not None and not 0.0 <= min_confidence <= 1.0:
            raise ValueError("min_confidence must be in [0, 1]")
        names = [a.name for a in assistants]
        duplicates = sorted({str(n) for n in names if names.count(n) > 1})
        if duplicates:
            log.warning(f"RouterAssistant: duplicate assistant names {duplicates}; "
                        "stateful routing and name-based selection pick the first match")

    def _share_stores(self) -> None:
        # Every assistant must read and write the same history and state:
        # routing decisions and handoffs depend on it.
        for assistant in self._assistants:
            if assistant._state_store is not self._state_store:
                log.warning(f"Assistant {assistant.name} had a different state store; using the router's")
                assistant.set_state_store(self._state_store)
            if assistant._history_store is not self._history_store:
                log.warning(f"Assistant {assistant.name} had a different history store; using the router's")
                assistant.set_history_store(self._history_store)

    @property
    def assistants(self) -> list[BaseAssistant]:
        return list(self._assistants)

    # --- routing --------------------------------------------------------------

    def _session_expired(self, state: dict) -> bool:
        if not self.session_timeout:
            return False
        last = _parse_timestamp(state.get(LAST_TURN_AT_KEY))
        return last is not None and (datetime.now(timezone.utc) - last).total_seconds() > self.session_timeout

    async def build_routing_context(self,
                                    lead: ConversationLead,
                                    text: str,
                                    raw_message: Optional[Message] = None) -> RoutingContext:
        session_id = lead.get_session_id()
        state = dict(await self._state_store.get_store(session_id) or {})
        history = await self._history_store.get_history(session_id) or []
        routing_state = {} if self._session_expired(state) else state
        return RoutingContext(
            lead=lead,
            text=text or "",
            raw_message=raw_message,
            state=state,
            history=history,
            assistants=list(self._assistants),
            active_agent=find_assistant(routing_state.get(ACTIVE_AGENT_KEY), self._assistants),
            flow_lock=routing_state.get(FLOW_LOCK_KEY),
            last_turn_at=_parse_timestamp(state.get(LAST_TURN_AT_KEY)),
            context_window=build_context_window(history, routing_state, self.context_turns, text=text),
        )

    def _check_decision(self, decision: Any) -> Optional[str]:
        """Why ``decision`` cannot be dispatched, or None when it can."""
        if decision is None:
            return "abstained"
        if not isinstance(decision, RouteDecision):
            return f"invalid_decision:{type(decision).__name__}"
        if not any(decision.assistant is a for a in self._assistants):
            return "unknown_assistant"
        if self.min_confidence is not None and decision.confidence is not None \
                and decision.confidence < self.min_confidence:
            return "low_confidence"
        return None

    def _fallback(self, decision: Any, cause: str, error: Optional[Exception]) -> RouteDecision:
        if self.fallback_assistant is not None:
            signals = {"fallback_cause": cause}
            if isinstance(decision, RouteDecision):
                signals["rejected_assistant"] = getattr(decision.assistant, "name", None)
                signals["rejected_confidence"] = decision.confidence
            if error is not None:
                signals["error"] = f"{type(error).__name__}: {error}"
            return RouteDecision(assistant=self.fallback_assistant, reason=f"fallback:{cause}", signals=signals)
        if cause == "low_confidence":
            log.warning(f"{self.name}: low confidence {decision.confidence} for {decision.assistant.name}, "
                        "no fallback_assistant configured; keeping the decision")
            return decision
        raise NoRouteError(f"{self.name}: no route ({cause}) and no fallback_assistant configured") from error

    async def select_route(self, ctx: RoutingContext) -> RouteDecision:
        """Run the strategy, validate its decision, and apply the fallback policy."""
        started = time.perf_counter()
        decision, error = None, None
        try:
            decision = await resolve_selection(self.strategy.select(ctx))
            cause = self._check_decision(decision)
        except Exception as e:
            error = e
            cause = f"error:{type(e).__name__}"
            log.error(f"{self.name}: routing strategy {type(self.strategy).__name__} failed: {e!r}")
        if cause is not None:
            decision = self._fallback(decision, cause, error)
        self._log_decision(ctx, decision, (time.perf_counter() - started) * 1000)
        return decision

    def _log_decision(self, ctx: RoutingContext, decision: RouteDecision, latency_ms: float) -> None:
        log.bind(session_id=ctx.session_id, router=self.name).info(
            f"{self.name}: routed to {decision.assistant.name!r} reason={decision.reason} "
            f"confidence={decision.confidence} signals={decision.signals} "
            f"active_agent={getattr(ctx.active_agent, 'name', None)!r} latency_ms={latency_ms:.1f}"
        )

    async def route(self, lead: ConversationLead, text: str, raw_message: Optional[Message] = None) -> RouteDecision:
        """Select the assistant for ``text`` without dispatching or changing routing state."""
        return await self.select_route(await self.build_routing_context(lead, text, raw_message))

    async def get_assistant(self, lead: ConversationLead, message: Union[Message, str]) -> BaseAssistant:
        text = message.text if isinstance(message, Message) else message
        raw = message if isinstance(message, Message) else None
        return (await self.route(lead, text, raw)).assistant

    # --- routing state ----------------------------------------------------------

    async def _set_state(self, session_id: str, key: str, value: Any) -> None:
        await self._state_store.set_key_value(session_id, key, value)

    async def _handle_handoff(self, ctx: RoutingContext, decision: RouteDecision) -> None:
        """Update routing state between selection and dispatch."""
        if not self.track_routing_state:
            return
        session_id = ctx.session_id
        if ctx.state.get(HANDOFF_REQUEST_KEY):
            await self._set_state(session_id, HANDOFF_REQUEST_KEY, None)
        if self._session_expired(ctx.state) and ctx.state.get(FLOW_LOCK_KEY):
            await self._set_state(session_id, FLOW_LOCK_KEY, None)

        previous, target = ctx.active_agent, decision.assistant
        if previous is target:
            return
        log.info(f"{self.name}: handoff {getattr(previous, 'name', None)!r} -> {target.name!r} ({decision.reason})")
        if previous is not None and ctx.flow_lock and self.park_locked_flows:
            await self._park_flow(ctx, previous, target, decision)
        await self._set_state(session_id, ACTIVE_AGENT_KEY, target.name)

    async def _park_flow(self, ctx: RoutingContext, previous: BaseAssistant, target: BaseAssistant,
                         decision: RouteDecision) -> None:
        handoff_context = {
            "from_agent": previous.name,
            "to_agent": target.name,
            "parked_flow": ctx.flow_lock,
            "parked_state": ctx.state.get(FLOW_STATE_KEY),
            "reason": decision.reason,
        }
        log.info(f"{self.name}: parking flow {ctx.flow_lock!r} of {previous.name!r}")
        await self._set_state(ctx.session_id, HANDOFF_CONTEXT_KEY, handoff_context)
        await self._set_state(ctx.session_id, FLOW_LOCK_KEY, None)
        await self._set_state(ctx.session_id, FLOW_STATE_KEY, None)

    async def _commit_turn(self, ctx: RoutingContext, decision: RouteDecision) -> None:
        if not self.track_routing_state:
            return
        await self._set_state(ctx.session_id, ACTIVE_AGENT_KEY, decision.assistant.name)
        await self._set_state(ctx.session_id, LAST_TURN_AT_KEY, datetime.now(timezone.utc).isoformat())

    # --- dispatch ---------------------------------------------------------------

    async def _emit_route_event(self, ctx: RoutingContext, decision: RouteDecision, message: Message) -> None:
        if self.ROUTE_EVENT not in self.event_handlers:
            return
        data = {
            "assistant": decision.assistant.name,
            "confidence": decision.confidence,
            "reason": decision.reason,
            "signals": decision.signals,
            "previous_agent": getattr(ctx.active_agent, "name", None),
        }
        try:
            await self.call_event(self.ROUTE_EVENT, ctx.lead, message, data=data)
        except Exception as e:
            log.error(f"{self.name}: '{self.ROUTE_EVENT}' event handler failed: {e!r}")

    async def _forward_message_event(self, assistant: BaseAssistant, message: Message) -> bool:
        """Fire the selected assistant's ``message`` event. False when it disables the AI response."""
        if not self.forward_message_events or "message" not in assistant.get_events():
            return True
        response = await assistant.call_event("message", message.lead, message)
        if response is not None and getattr(response, "disable_ai_response", False):
            log.warning(f"{assistant.name}: 'message' event disabled the AI response")
            return False
        return True

    async def new_message(self, message: Message, local_state: dict = {}):
        ctx = await self.build_routing_context(message.lead, message.text, raw_message=message)
        decision = await self.select_route(ctx)
        assistant = decision.assistant
        await self._handle_handoff(ctx, decision)
        await self._emit_route_event(ctx, decision, message)

        if await self._forward_message_event(assistant, message):
            # Pass chunks through as they come: never buffer the child's stream.
            async for chunk in assistant.new_message(message, local_state):
                yield chunk
        await self._commit_turn(ctx, decision)

    async def blend(self, lead: ConversationLead, text: str, history_length: int = None):
        assistant = await self.get_assistant(lead, text)
        return await assistant.blend(lead, text, history_length)

    async def do_insights(self, lead: ConversationLead, targets: dict = {}, history_length: int = 10):
        log.warning(f"{self.name}: do_insights is not implemented for routers")
        return {}

    async def append_message_to_history(self, lead: ConversationLead, message: str, role: str = "assistant"):
        from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

        from cel.assistants.macaw.macaw_history_adapter import MacawHistoryAdapter

        entries = {"assistant": AIMessage, "user": HumanMessage, "system": SystemMessage}
        if role not in entries:
            raise ValueError("role must be one of: assistant, user, system")
        await MacawHistoryAdapter(self._history_store).append_to_history(lead, entries[role](message))

    # --- handoff tool -------------------------------------------------------------

    def add_handoff_tool(self, name: str = "request_transfer") -> None:
        """Give every assistant a tool to hand the conversation to another one.

        The handoff takes effect on the next message; pair it with
        ``StickyAgentStrategy`` so the new agent keeps the conversation.
        """
        from cel.assistants.common import Param
        from cel.assistants.function_context import FunctionContext

        for assistant in self._assistants:
            others = [a.name for a in self._assistants if a is not assistant]
            if not others:
                continue
            params = [
                Param("assistant", "string", "Assistant that should take over the conversation", True, others),
                Param("reason", "string", "Why the conversation is transferred", False),
            ]

            async def transfer(session, params, _others=tuple(others)):
                target = params.get("assistant")
                if target not in _others:
                    return FunctionContext.response_text(f"Unknown assistant {target!r}. Choose one of: {list(_others)}")
                await request_handoff(self._state_store, session, target, params.get("reason"))
                return FunctionContext.response_text(f"Transfer to {target} requested. {target} answers the next message.")

            assistant.function(name, "Transfer the conversation to another assistant", params)(transfer)

    # --- client commands ------------------------------------------------------------

    async def process_client_command(self, lead: ConversationLead, command: str, args: list[str]):
        handlers = {
            "reset": self._cmd_reset,
            "state": self._cmd_state,
            "history": self._cmd_history,
            "set": self._cmd_set,
            "prompt": self._cmd_prompt,
            "route": self._cmd_route,
        }
        handler = handlers.get(command)
        if handler is None:
            return
        async for line in handler(lead, args or []):
            yield line

    async def _cmd_reset(self, lead: ConversationLead, args: list[str]):
        session_id = lead.get_session_id()
        await self._history_store.clear_history(session_id)
        yield "History cleared"
        if args and args[0] == "all":
            await self._state_store.clear_store(session_id)
            yield "State cleared"

    async def _cmd_state(self, lead: ConversationLead, args: list[str]):
        state = await self._state_store.get_store(lead.get_session_id())
        if not state:
            yield "No state found"
            return
        for key, value in state.items():
            yield f"{key}: {value}"

    async def _cmd_history(self, lead: ConversationLead, args: list[str]):
        history = await self._history_store.get_history(lead.get_session_id()) or []
        if not history:
            yield "History is empty"
            return
        for entry in history:
            yield json.dumps(entry, ensure_ascii=False, default=str)

    async def _cmd_set(self, lead: ConversationLead, args: list[str]):
        if len(args) < 2:
            yield "Not enough arguments"
            return
        key, value = args[0], " ".join(args[1:])
        await self._state_store.set_key_value(lead.get_session_id(), key, value)
        yield f"State updated: {key}: {value}"

    async def _active_or_default(self, lead: ConversationLead) -> BaseAssistant:
        name = await self._state_store.get_key_value(lead.get_session_id(), ACTIVE_AGENT_KEY)
        return find_assistant(name, self._assistants) or self.fallback_assistant or self._assistants[0]

    async def _cmd_prompt(self, lead: ConversationLead, args: list[str]):
        assistant = await self._active_or_default(lead)
        yield f"{self.name} ({type(self.strategy).__name__}) -> {assistant.name}"
        prompt = _prompt_text(assistant)
        if not prompt:
            yield "Prompt is empty"
            return
        if args and args[0] == "all":
            for i in range(0, len(prompt), PROMPT_CHUNK_SIZE):
                yield prompt[i:i + PROMPT_CHUNK_SIZE]
            return
        yield prompt[:PROMPT_CHUNK_SIZE]

    async def _cmd_route(self, lead: ConversationLead, args: list[str]):
        state = await self._state_store.get_store(lead.get_session_id()) or {}
        yield f"Strategy: {type(self.strategy).__name__}"
        active = state.get(ACTIVE_AGENT_KEY)
        for assistant in self._assistants:
            marker = "*" if assistant.name == active else "-"
            yield f"{marker} {assistant.name}: {assistant.description or ''}".rstrip()
        yield f"{FLOW_LOCK_KEY}: {state.get(FLOW_LOCK_KEY)}"
        yield f"{LAST_TURN_AT_KEY}: {state.get(LAST_TURN_AT_KEY)}"
