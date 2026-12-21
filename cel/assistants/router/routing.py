"""Core routing contract (ADR-0001): what a strategy receives, what it returns,
and the session state keys the router keeps for stateful routing.

A strategy only *selects* an assistant; ``RouterAssistant`` dispatches to it.
"""
from __future__ import annotations

import inspect
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Iterable, Optional, Protocol, runtime_checkable

if TYPE_CHECKING:
    from cel.assistants.base_assistant import BaseAssistant
    from cel.gateway.model.conversation_lead import ConversationLead
    from cel.gateway.model.message import Message
    from cel.stores.state.base_state_provider import BaseChatStateProvider


ACTIVE_AGENT_KEY = "active_agent"
FLOW_LOCK_KEY = "flow_lock"
FLOW_STATE_KEY = "flow_state"
LAST_TURN_AT_KEY = "last_turn_at"
HANDOFF_REQUEST_KEY = "handoff_to"
HANDOFF_CONTEXT_KEY = "handoff_context"

DEFAULT_CONTEXT_TURNS = 3
DEFAULT_CONTEXT_MAX_CHARS = 200

_ROLE_ALIASES = {
    "human": "user",
    "user": "user",
    "ai": "assistant",
    "assistant": "assistant",
    "system": "system",
}
_LANGCHAIN_CLASS_ROLES = {
    "HumanMessage": "human",
    "AIMessage": "ai",
    "SystemMessage": "system",
}
_NAME_STRIP_CHARS = " \t\r\n\"'`*.:;,!?-_()[]{}<>"


class RoutingError(Exception):
    """A routing strategy failed or returned something the router cannot dispatch."""


class NoRouteError(RoutingError):
    """No strategy produced a decision and there is no fallback assistant."""


@dataclass
class RoutingContext:
    """Normalized input for routing decisions."""
    lead: "ConversationLead"
    text: str
    raw_message: Optional["Message"]
    state: dict
    history: list
    assistants: list

    active_agent: Optional["BaseAssistant"] = None
    flow_lock: Optional[str] = None
    last_turn_at: Optional[datetime] = None
    context_window: Optional[list] = None

    @property
    def session_id(self) -> str:
        return self.lead.get_session_id()


@dataclass
class RouteDecision:
    """Output of a routing decision."""
    assistant: "BaseAssistant"
    confidence: Optional[float] = None
    reason: Optional[str] = None
    signals: Optional[dict] = None

    def __post_init__(self):
        if self.confidence is not None and not 0.0 <= self.confidence <= 1.0:
            raise ValueError(f"RouteDecision.confidence must be in [0, 1], got {self.confidence}")


@runtime_checkable
class RoutingStrategy(Protocol):
    """Anything with an async ``select`` that returns a decision, or None to abstain."""

    async def select(self, ctx: RoutingContext) -> Optional[RouteDecision]:
        ...


async def resolve_selection(result: Any) -> Any:
    """Await ``result`` when a strategy or selector returned an awaitable."""
    if inspect.isawaitable(result):
        return await result
    return result


def normalize_assistant_name(name: Any) -> str:
    return str(name).strip(_NAME_STRIP_CHARS).casefold()


def find_assistant(name: Any, assistants: Iterable["BaseAssistant"]) -> Optional["BaseAssistant"]:
    """Find an assistant by name, ignoring case, surrounding whitespace, quotes and punctuation."""
    if name is None:
        return None
    assistants = list(assistants)
    for assistant in assistants:
        if assistant.name == name:
            return assistant
    wanted = normalize_assistant_name(name)
    if not wanted:
        return None
    for assistant in assistants:
        if assistant.name is not None and normalize_assistant_name(assistant.name) == wanted:
            return assistant
    return None


def _content_to_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return " ".join(parts)
    return str(content)


def _entry_fields(entry: Any) -> tuple:
    """(role, content, metadata) of a history entry: LangChain-serialized dict, plain dict or message object."""
    if isinstance(entry, dict):
        fields = entry.get("kwargs") if isinstance(entry.get("kwargs"), dict) else entry
        role = fields.get("type") or fields.get("role")
        lc_id = entry.get("id")
        if role in (None, "constructor") and isinstance(lc_id, list) and lc_id:
            role = _LANGCHAIN_CLASS_ROLES.get(lc_id[-1])
        content = fields.get("content", fields.get("text"))
        metadata = fields.get("additional_kwargs") or fields.get("metadata") or entry.get("metadata") or {}
        return role, content, metadata
    role = getattr(entry, "type", None) or getattr(entry, "role", None)
    metadata = getattr(entry, "additional_kwargs", None) or getattr(entry, "metadata", None) or {}
    return role, getattr(entry, "content", None), metadata


def history_entry_to_turn(entry: Any, max_chars: int = DEFAULT_CONTEXT_MAX_CHARS) -> Optional[dict]:
    """Compact ``{"role", "text", "agent"}`` view of one history entry; None for tool calls and empty turns."""
    role, content, metadata = _entry_fields(entry)
    role = _ROLE_ALIASES.get(str(role).lower()) if role else None
    text = _content_to_text(content).strip()
    if role is None or not text:
        return None
    agent = metadata.get("agent") if isinstance(metadata, dict) else None
    return {"role": role, "text": text[:max_chars], "agent": agent}


def build_context_window(history: list,
                         state: dict,
                         n_turns: int = DEFAULT_CONTEXT_TURNS,
                         *,
                         text: Optional[str] = None,
                         max_chars: int = DEFAULT_CONTEXT_MAX_CHARS) -> list:
    """Last ``n_turns`` turns (two messages each), the current message when given,
    and a final entry with the routing state (``active_agent`` and ``flow_lock``)."""
    state = state or {}
    turns = [turn for turn in (history_entry_to_turn(h, max_chars) for h in history or []) if turn]
    window = turns[-n_turns * 2:] if n_turns > 0 else []
    if text:
        window.append({"role": "user", "text": text[:max_chars], "agent": None})
    window.append({"active_agent": state.get(ACTIVE_AGENT_KEY), "flow_lock": state.get(FLOW_LOCK_KEY)})
    return window


def format_context_window(window: Optional[list]) -> str:
    """Plain-text dialog (``role: text`` lines) of a context window, for prompts."""
    lines = []
    for item in window or []:
        if "role" in item:
            agent = f" ({item['agent']})" if item.get("agent") else ""
            lines.append(f"{item['role']}{agent}: {item['text']}")
    return "\n".join(lines)


async def request_handoff(state_store: "BaseChatStateProvider",
                          session_id: str,
                          assistant_name: str,
                          reason: Optional[str] = None) -> None:
    """Ask the router to hand the conversation to ``assistant_name`` on the next message.

    Call it from a tool of the active assistant. ``StickyAgentStrategy`` honors the
    request; the router consumes it once the next message is routed.
    """
    await state_store.set_key_value(session_id, HANDOFF_REQUEST_KEY, {"assistant": assistant_name, "reason": reason})
