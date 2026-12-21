from typing import TYPE_CHECKING

from cel._lazy import lazy_exports

__all__ = [
    "RunMode",
    "TelegramAttachment",
    "TelegramConnector",
    "TelegramLead",
    "TelegramMessage",
]

__getattr__, __dir__ = lazy_exports(__name__, {
    "cel.connectors.telegram.model.telegram_attachment": ("TelegramAttachment",),
    "cel.connectors.telegram.model.telegram_lead": ("TelegramLead",),
    "cel.connectors.telegram.model.telegram_message": ("TelegramMessage",),
    "cel.connectors.telegram.run_mode": ("RunMode",),
    "cel.connectors.telegram.telegram_connector": ("TelegramConnector",),
}, globals())

if TYPE_CHECKING:
    from cel.connectors.telegram.model.telegram_attachment import TelegramAttachment as TelegramAttachment
    from cel.connectors.telegram.model.telegram_lead import TelegramLead as TelegramLead
    from cel.connectors.telegram.model.telegram_message import TelegramMessage as TelegramMessage
    from cel.connectors.telegram.run_mode import RunMode as RunMode
    from cel.connectors.telegram.telegram_connector import TelegramConnector as TelegramConnector
