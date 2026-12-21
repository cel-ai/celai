import warnings

from cel.assistants.base_assistant import BaseAssistant
from cel.assistants.router.logic_strategy import LogicRoutingStrategy
from cel.assistants.router.router_assistant import RouterAssistant
from cel.stores.history.base_history_provider import BaseHistoryProvider
from cel.stores.state.base_state_provider import BaseChatStateProvider


class LogicRouter(RouterAssistant):
    """Deprecated: use ``RouterAssistant(assistants, strategy=LogicRoutingStrategy(selector))``.

    Kept for backward compatibility and removed in 1.0. Routes every message with
    ``assistant_selector_func`` and keeps the 0.9 behavior: no routing state is
    written to the session, and selector errors raise instead of falling back.
    """

    def __init__(self,
                 assistants: list[BaseAssistant],
                 assistant_selector_func: callable,
                 history_store: BaseHistoryProvider = None,
                 state_store: BaseChatStateProvider = None):
        warnings.warn(
            "LogicRouter is deprecated and will be removed in celai 1.0. Use "
            "RouterAssistant(assistants=..., strategy=LogicRoutingStrategy(selector)) instead "
            "(see docs/adr/0001-message-routing-architecture.md).",
            DeprecationWarning,
            stacklevel=2,
        )
        if not callable(assistant_selector_func):
            raise TypeError("Assistant selector function must be a callable")
        super().__init__(
            assistants=assistants,
            strategy=LogicRoutingStrategy(assistant_selector_func),
            name="Logic Router Assistant",
            description="This assistant routes the user to the most suitable assistant based on a logic function",
            history_store=history_store,
            state_store=state_store,
            track_routing_state=False,
        )
        self._assistant_selector_func = assistant_selector_func
