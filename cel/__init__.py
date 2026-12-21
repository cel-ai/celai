"""Cel.ai: build AI assistants and serve them over messaging channels.

Core classes are importable from here; connectors, stores, middlewares and RAG
live in ``cel.connectors``, ``cel.stores``, ``cel.middlewares`` and ``cel.rag``.
Everything loads on first access. Deep module paths keep working, and remain
the right targets for ``mock.patch`` and for serialized lead class paths.
"""
from typing import TYPE_CHECKING

from cel._lazy import lazy_exports

__all__ = [
    "AgenticRouter",
    "AsyncStateManager",
    "BaseAssistant",
    "BaseConnector",
    "BaseMiddleware",
    "CascadeRoutingStrategy",
    "ChatOpenRouter",
    "ContactAttachment",
    "ConversationLead",
    "ConversationPeer",
    "DecisionModelRoutingStrategy",
    "EventResponse",
    "Events",
    "FallbackRoutingStrategy",
    "FileAttachment",
    "FunctionContext",
    "FunctionDefinition",
    "FunctionResponse",
    "HttpCallbackProvider",
    "LLMIntentRoutingStrategy",
    "LocationAttachment",
    "LogicRouter",
    "LogicRoutingStrategy",
    "MacawAssistant",
    "MacawSettings",
    "Message",
    "MessageAttachment",
    "MessageAttachmentType",
    "MessageGateway",
    "MessageGatewayContext",
    "NoRouteError",
    "OutgoingButtonsMessage",
    "OutgoingLinkMessage",
    "OutgoingMessage",
    "OutgoingMessageType",
    "OutgoingSelectMessage",
    "OutgoingTextMessage",
    "Param",
    "PromptTemplate",
    "RequestContext",
    "RequestMode",
    "RouteDecision",
    "RouterAssistant",
    "RoutingContext",
    "RoutingStrategy",
    "StickyAgentStrategy",
    "StreamMode",
    "get_registered_lead_class",
    "outgoing_message_from_dict",
    "register_lead_class",
]

__getattr__, __dir__ = lazy_exports(__name__, {
    "cel.assistants.base_assistant": ("BaseAssistant", "Events"),
    "cel.assistants.common": ("EventResponse", "FunctionDefinition", "Param"),
    "cel.assistants.function_context": ("FunctionContext",),
    "cel.assistants.function_response": ("FunctionResponse", "RequestMode"),
    "cel.assistants.macaw.custom_chat_models.chat_open_router": ("ChatOpenRouter",),
    "cel.assistants.macaw.macaw_assistant": ("MacawAssistant",),
    "cel.assistants.macaw.macaw_settings": ("MacawSettings",),
    "cel.assistants.request_context": ("RequestContext",),
    "cel.assistants.router.agentic_router": ("AgenticRouter",),
    "cel.assistants.router.cascade_strategy": ("CascadeRoutingStrategy", "FallbackRoutingStrategy"),
    "cel.assistants.router.decision_model_strategy": ("DecisionModelRoutingStrategy",),
    "cel.assistants.router.llm_intent_strategy": ("LLMIntentRoutingStrategy",),
    "cel.assistants.router.logic_router": ("LogicRouter",),
    "cel.assistants.router.logic_strategy": ("LogicRoutingStrategy",),
    "cel.assistants.router.router_assistant": ("RouterAssistant",),
    "cel.assistants.router.routing": ("NoRouteError", "RouteDecision", "RoutingContext", "RoutingStrategy"),
    "cel.assistants.router.sticky_strategy": ("StickyAgentStrategy",),
    "cel.assistants.state_manager": ("AsyncStateManager",),
    "cel.gateway.http_callbacks": ("HttpCallbackProvider",),
    "cel.gateway.message_gateway": ("MessageGateway", "StreamMode"),
    "cel.gateway.model.attachment": (
        "ContactAttachment",
        "FileAttachment",
        "LocationAttachment",
        "MessageAttachment",
        "MessageAttachmentType",
    ),
    "cel.gateway.model.base_connector": ("BaseConnector",),
    "cel.gateway.model.conversation_lead": (
        "ConversationLead",
        "get_registered_lead_class",
        "register_lead_class",
    ),
    "cel.gateway.model.conversation_peer": ("ConversationPeer",),
    "cel.gateway.model.message": ("Message",),
    "cel.gateway.model.message_gateway_context": ("MessageGatewayContext",),
    "cel.gateway.model.middleware": ("BaseMiddleware",),
    "cel.gateway.model.outgoing.outgoing_message": ("OutgoingMessage", "OutgoingMessageType"),
    "cel.gateway.model.outgoing.outgoing_message_buttons": ("OutgoingButtonsMessage",),
    "cel.gateway.model.outgoing.outgoing_message_factory": ("outgoing_message_from_dict",),
    "cel.gateway.model.outgoing.outgoing_message_link": ("OutgoingLinkMessage",),
    "cel.gateway.model.outgoing.outgoing_message_select": ("OutgoingSelectMessage",),
    "cel.gateway.model.outgoing.outgoing_message_text": ("OutgoingTextMessage",),
    "cel.prompt.prompt_template": ("PromptTemplate",),
}, globals())

if TYPE_CHECKING:
    from cel.assistants.base_assistant import BaseAssistant as BaseAssistant
    from cel.assistants.base_assistant import Events as Events
    from cel.assistants.common import EventResponse as EventResponse
    from cel.assistants.common import FunctionDefinition as FunctionDefinition
    from cel.assistants.common import Param as Param
    from cel.assistants.function_context import FunctionContext as FunctionContext
    from cel.assistants.function_response import FunctionResponse as FunctionResponse
    from cel.assistants.function_response import RequestMode as RequestMode
    from cel.assistants.macaw.custom_chat_models.chat_open_router import ChatOpenRouter as ChatOpenRouter
    from cel.assistants.macaw.macaw_assistant import MacawAssistant as MacawAssistant
    from cel.assistants.macaw.macaw_settings import MacawSettings as MacawSettings
    from cel.assistants.request_context import RequestContext as RequestContext
    from cel.assistants.router.agentic_router import AgenticRouter as AgenticRouter
    from cel.assistants.router.cascade_strategy import CascadeRoutingStrategy as CascadeRoutingStrategy
    from cel.assistants.router.cascade_strategy import FallbackRoutingStrategy as FallbackRoutingStrategy
    from cel.assistants.router.decision_model_strategy import DecisionModelRoutingStrategy as DecisionModelRoutingStrategy
    from cel.assistants.router.llm_intent_strategy import LLMIntentRoutingStrategy as LLMIntentRoutingStrategy
    from cel.assistants.router.logic_router import LogicRouter as LogicRouter
    from cel.assistants.router.logic_strategy import LogicRoutingStrategy as LogicRoutingStrategy
    from cel.assistants.router.router_assistant import RouterAssistant as RouterAssistant
    from cel.assistants.router.routing import NoRouteError as NoRouteError
    from cel.assistants.router.routing import RouteDecision as RouteDecision
    from cel.assistants.router.routing import RoutingContext as RoutingContext
    from cel.assistants.router.routing import RoutingStrategy as RoutingStrategy
    from cel.assistants.router.sticky_strategy import StickyAgentStrategy as StickyAgentStrategy
    from cel.assistants.state_manager import AsyncStateManager as AsyncStateManager
    from cel.gateway.http_callbacks import HttpCallbackProvider as HttpCallbackProvider
    from cel.gateway.message_gateway import MessageGateway as MessageGateway
    from cel.gateway.message_gateway import StreamMode as StreamMode
    from cel.gateway.model.attachment import ContactAttachment as ContactAttachment
    from cel.gateway.model.attachment import FileAttachment as FileAttachment
    from cel.gateway.model.attachment import LocationAttachment as LocationAttachment
    from cel.gateway.model.attachment import MessageAttachment as MessageAttachment
    from cel.gateway.model.attachment import MessageAttachmentType as MessageAttachmentType
    from cel.gateway.model.base_connector import BaseConnector as BaseConnector
    from cel.gateway.model.conversation_lead import ConversationLead as ConversationLead
    from cel.gateway.model.conversation_lead import get_registered_lead_class as get_registered_lead_class
    from cel.gateway.model.conversation_lead import register_lead_class as register_lead_class
    from cel.gateway.model.conversation_peer import ConversationPeer as ConversationPeer
    from cel.gateway.model.message import Message as Message
    from cel.gateway.model.message_gateway_context import MessageGatewayContext as MessageGatewayContext
    from cel.gateway.model.middleware import BaseMiddleware as BaseMiddleware
    from cel.gateway.model.outgoing.outgoing_message import OutgoingMessage as OutgoingMessage
    from cel.gateway.model.outgoing.outgoing_message import OutgoingMessageType as OutgoingMessageType
    from cel.gateway.model.outgoing.outgoing_message_buttons import OutgoingButtonsMessage as OutgoingButtonsMessage
    from cel.gateway.model.outgoing.outgoing_message_factory import outgoing_message_from_dict as outgoing_message_from_dict
    from cel.gateway.model.outgoing.outgoing_message_link import OutgoingLinkMessage as OutgoingLinkMessage
    from cel.gateway.model.outgoing.outgoing_message_select import OutgoingSelectMessage as OutgoingSelectMessage
    from cel.gateway.model.outgoing.outgoing_message_text import OutgoingTextMessage as OutgoingTextMessage
    from cel.prompt.prompt_template import PromptTemplate as PromptTemplate
