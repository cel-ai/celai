from typing import TYPE_CHECKING

from cel._lazy import lazy_exports

__all__ = [
    "OutgoingButtonsMessage",
    "OutgoingLinkMessage",
    "OutgoingMessage",
    "OutgoingMessageType",
    "OutgoingSelectMessage",
    "OutgoingTextMessage",
    "outgoing_message_from_dict",
]

__getattr__, __dir__ = lazy_exports(__name__, {
    "cel.gateway.model.outgoing.outgoing_message": ("OutgoingMessage", "OutgoingMessageType"),
    "cel.gateway.model.outgoing.outgoing_message_buttons": ("OutgoingButtonsMessage",),
    "cel.gateway.model.outgoing.outgoing_message_factory": ("outgoing_message_from_dict",),
    "cel.gateway.model.outgoing.outgoing_message_link": ("OutgoingLinkMessage",),
    "cel.gateway.model.outgoing.outgoing_message_select": ("OutgoingSelectMessage",),
    "cel.gateway.model.outgoing.outgoing_message_text": ("OutgoingTextMessage",),
}, globals())

if TYPE_CHECKING:
    from cel.gateway.model.outgoing.outgoing_message import OutgoingMessage as OutgoingMessage
    from cel.gateway.model.outgoing.outgoing_message import OutgoingMessageType as OutgoingMessageType
    from cel.gateway.model.outgoing.outgoing_message_buttons import OutgoingButtonsMessage as OutgoingButtonsMessage
    from cel.gateway.model.outgoing.outgoing_message_factory import outgoing_message_from_dict as outgoing_message_from_dict
    from cel.gateway.model.outgoing.outgoing_message_link import OutgoingLinkMessage as OutgoingLinkMessage
    from cel.gateway.model.outgoing.outgoing_message_select import OutgoingSelectMessage as OutgoingSelectMessage
    from cel.gateway.model.outgoing.outgoing_message_text import OutgoingTextMessage as OutgoingTextMessage
