"""Multi-assistant routing (ADR-0001).

``RouterAssistant`` dispatches each message to the assistant a
``RoutingStrategy`` selects. Strategies: ``LogicRoutingStrategy`` (your
function), ``DecisionModelRoutingStrategy`` (typed decision models such as
TypeSafe Jev), ``LLMIntentRoutingStrategy`` (chat LLM), ``StickyAgentStrategy``
(stay until handoff), ``CascadeRoutingStrategy`` (ordered tiers) and
``FallbackRoutingStrategy``. ``LogicRouter`` and ``AgenticRouter`` are
deprecated shims over ``RouterAssistant``.
"""
from typing import TYPE_CHECKING

from cel._lazy import lazy_exports

__all__ = [
    "AgenticRouter",
    "BoolAnswer",
    "BoolQuestion",
    "CascadeRoutingStrategy",
    "ChoiceAnswer",
    "ChoiceQuestion",
    "DecisionAuthError",
    "DecisionMalformedResponseError",
    "DecisionModelAdapter",
    "DecisionModelError",
    "DecisionModelRoutingStrategy",
    "DecisionProviderError",
    "DecisionRateLimitError",
    "DecisionResult",
    "DecisionState",
    "DecisionTimeoutError",
    "FallbackRoutingStrategy",
    "LLMIntentRoutingStrategy",
    "LogicRouter",
    "LogicRoutingStrategy",
    "NoRouteError",
    "RouteDecision",
    "RouterAssistant",
    "RoutingContext",
    "RoutingError",
    "RoutingStrategy",
    "ScoreAnswer",
    "ScoreQuestion",
    "StickyAgentStrategy",
    "SystemOneDecisionAdapter",
    "build_context_window",
    "request_handoff",
]

__getattr__, __dir__ = lazy_exports(__name__, {
    "cel.assistants.router.agentic_router": ("AgenticRouter",),
    "cel.assistants.router.cascade_strategy": ("CascadeRoutingStrategy", "FallbackRoutingStrategy"),
    "cel.assistants.router.decision_model_strategy": ("DecisionModelRoutingStrategy",),
    "cel.assistants.router.decision_models": (
        "BoolAnswer",
        "BoolQuestion",
        "ChoiceAnswer",
        "ChoiceQuestion",
        "DecisionAuthError",
        "DecisionMalformedResponseError",
        "DecisionModelAdapter",
        "DecisionModelError",
        "DecisionProviderError",
        "DecisionRateLimitError",
        "DecisionResult",
        "DecisionState",
        "DecisionTimeoutError",
        "ScoreAnswer",
        "ScoreQuestion",
    ),
    "cel.assistants.router.llm_intent_strategy": ("LLMIntentRoutingStrategy",),
    "cel.assistants.router.logic_router": ("LogicRouter",),
    "cel.assistants.router.logic_strategy": ("LogicRoutingStrategy",),
    "cel.assistants.router.router_assistant": ("RouterAssistant",),
    "cel.assistants.router.routing": (
        "NoRouteError",
        "RouteDecision",
        "RoutingContext",
        "RoutingError",
        "RoutingStrategy",
        "build_context_window",
        "request_handoff",
    ),
    "cel.assistants.router.sticky_strategy": ("StickyAgentStrategy",),
    "cel.assistants.router.system_one_adapter": ("SystemOneDecisionAdapter",),
}, globals())

if TYPE_CHECKING:
    from cel.assistants.router.agentic_router import AgenticRouter as AgenticRouter
    from cel.assistants.router.cascade_strategy import CascadeRoutingStrategy as CascadeRoutingStrategy
    from cel.assistants.router.cascade_strategy import FallbackRoutingStrategy as FallbackRoutingStrategy
    from cel.assistants.router.decision_model_strategy import DecisionModelRoutingStrategy as DecisionModelRoutingStrategy
    from cel.assistants.router.decision_models import BoolAnswer as BoolAnswer
    from cel.assistants.router.decision_models import BoolQuestion as BoolQuestion
    from cel.assistants.router.decision_models import ChoiceAnswer as ChoiceAnswer
    from cel.assistants.router.decision_models import ChoiceQuestion as ChoiceQuestion
    from cel.assistants.router.decision_models import DecisionAuthError as DecisionAuthError
    from cel.assistants.router.decision_models import DecisionMalformedResponseError as DecisionMalformedResponseError
    from cel.assistants.router.decision_models import DecisionModelAdapter as DecisionModelAdapter
    from cel.assistants.router.decision_models import DecisionModelError as DecisionModelError
    from cel.assistants.router.decision_models import DecisionProviderError as DecisionProviderError
    from cel.assistants.router.decision_models import DecisionRateLimitError as DecisionRateLimitError
    from cel.assistants.router.decision_models import DecisionResult as DecisionResult
    from cel.assistants.router.decision_models import DecisionState as DecisionState
    from cel.assistants.router.decision_models import DecisionTimeoutError as DecisionTimeoutError
    from cel.assistants.router.decision_models import ScoreAnswer as ScoreAnswer
    from cel.assistants.router.decision_models import ScoreQuestion as ScoreQuestion
    from cel.assistants.router.llm_intent_strategy import LLMIntentRoutingStrategy as LLMIntentRoutingStrategy
    from cel.assistants.router.logic_router import LogicRouter as LogicRouter
    from cel.assistants.router.logic_strategy import LogicRoutingStrategy as LogicRoutingStrategy
    from cel.assistants.router.router_assistant import RouterAssistant as RouterAssistant
    from cel.assistants.router.routing import NoRouteError as NoRouteError
    from cel.assistants.router.routing import RouteDecision as RouteDecision
    from cel.assistants.router.routing import RoutingContext as RoutingContext
    from cel.assistants.router.routing import RoutingError as RoutingError
    from cel.assistants.router.routing import RoutingStrategy as RoutingStrategy
    from cel.assistants.router.routing import build_context_window as build_context_window
    from cel.assistants.router.routing import request_handoff as request_handoff
    from cel.assistants.router.sticky_strategy import StickyAgentStrategy as StickyAgentStrategy
    from cel.assistants.router.system_one_adapter import SystemOneDecisionAdapter as SystemOneDecisionAdapter
