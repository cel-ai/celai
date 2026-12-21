import math
import warnings

from cel.assistants.base_assistant import BaseAssistant
from cel.assistants.router.llm_intent_strategy import LLMIntentRoutingStrategy
from cel.assistants.router.router_assistant import RouterAssistant
from cel.assistants.router.utils import build_router_query
from cel.gateway.model.conversation_lead import ConversationLead
from cel.stores.history.base_history_provider import BaseHistoryProvider
from cel.stores.state.base_state_provider import BaseChatStateProvider


class AgenticRouter(RouterAssistant):
    """Deprecated: use ``RouterAssistant(assistants, strategy=LLMIntentRoutingStrategy(...))``.

    Kept for backward compatibility and removed in 1.0. An LLM reads the recent
    dialog and the assistants' names and descriptions, and picks the assistant
    for each message. The LLM call is awaited, so it no longer blocks the event
    loop. When the LLM is unsure, answers an unknown name or fails, the message
    goes to ``assistants[default_assistant]``.

    Args:
        assistants: Assistants to route between.
        history_store: Shared history store. Defaults to an in-memory store.
        state_store: Shared state store. Defaults to an in-memory store.
        history_length: Previous messages the LLM reads.
        llm: LangChain chat model. Defaults to ``ChatOpenAI(model="gpt-4o")``.
        default_assistant: Index of the assistant used when the intent is unclear.
    """

    def __init__(self,
                 assistants: list[BaseAssistant],
                 history_store: BaseHistoryProvider = None,
                 state_store: BaseChatStateProvider = None,
                 history_length: int = 5,
                 llm=None,
                 default_assistant: int = 0):
        warnings.warn(
            "AgenticRouter is deprecated and will be removed in celai 1.0. Use "
            "RouterAssistant(assistants=..., strategy=LLMIntentRoutingStrategy(...)) instead "
            "(see docs/adr/0001-message-routing-architecture.md).",
            DeprecationWarning,
            stacklevel=2,
        )
        if not assistants:
            raise ValueError("At least one assistant is required")
        if not 0 <= default_assistant < len(assistants):
            raise ValueError("Default assistant index out of range")

        default = assistants[default_assistant]
        super().__init__(
            assistants=assistants,
            strategy=LLMIntentRoutingStrategy(llm=llm, default_assistant=default),
            name="Router Assistant",
            description="This assistant routes messages to other assistants",
            history_store=history_store,
            state_store=state_store,
            fallback_assistant=default,
            context_turns=max(1, math.ceil(history_length / 2)),
            track_routing_state=False,
        )
        self._current_assistant = default
        self._history_length = history_length
        self._llm = llm

    async def infer_best_assistant(self, input_text: str) -> BaseAssistant:
        """Get the assistant that best fits ``input_text`` (a plain-text dialog)."""
        decision = await self.strategy.infer(input_text, self._assistants)
        return decision.assistant if decision is not None else self._current_assistant

    async def build_dialog(self, lead: ConversationLead, text: str):
        """Last ``history_length`` messages plus ``text``, as ``{"role", "text"}`` dicts."""
        query = await build_router_query(self._history_store, lead, text, length=self._history_length)
        query.append({"role": "user", "text": text})
        return query

    async def format_dialog_to_plain_text(self, dialog: list[dict]):
        return "\n".join(f"{d['role']}: {d['text']}" for d in dialog)
