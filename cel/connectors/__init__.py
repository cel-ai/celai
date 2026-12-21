"""Channel connectors with their leads and messages.

Each connector's SDK (aiogram, pywa, livekit...) is imported only when that
connector is first accessed. WhatsApp-only helpers live in ``cel.connectors.whatsapp``.
"""
from typing import TYPE_CHECKING

from cel._lazy import lazy_exports

__all__ = [
    "CliConnector",
    "CliLead",
    "CliMessage",
    "LiveKitConnector",
    "LiveKitLead",
    "LiveKitMessage",
    "TelegramAttachment",
    "TelegramConnector",
    "TelegramLead",
    "TelegramMessage",
    "VAPIConnector",
    "VAPILead",
    "VAPIMessage",
    "WhatsappAttachment",
    "WhatsappConnector",
    "WhatsappLead",
    "WhatsappMessage",
    "hash_token",
]

__getattr__, __dir__ = lazy_exports(__name__, {
    "cel.connectors._common": ("hash_token",),
    "cel.connectors.cli.cli_connector": ("CliConnector",),
    "cel.connectors.cli.model.cli_lead": ("CliLead",),
    "cel.connectors.cli.model.cli_message": ("CliMessage",),
    "cel.connectors.livekit.livekit_connector": ("LiveKitConnector",),
    "cel.connectors.livekit.model.livekit_lead": ("LiveKitLead",),
    "cel.connectors.livekit.model.livekit_message": ("LiveKitMessage",),
    "cel.connectors.telegram.model.telegram_attachment": ("TelegramAttachment",),
    "cel.connectors.telegram.model.telegram_lead": ("TelegramLead",),
    "cel.connectors.telegram.model.telegram_message": ("TelegramMessage",),
    "cel.connectors.telegram.telegram_connector": ("TelegramConnector",),
    "cel.connectors.vapi.model.vapi_lead": ("VAPILead",),
    "cel.connectors.vapi.model.vapi_message": ("VAPIMessage",),
    "cel.connectors.vapi.vapi_connector": ("VAPIConnector",),
    "cel.connectors.whatsapp.model.whatsapp_attachment": ("WhatsappAttachment",),
    "cel.connectors.whatsapp.model.whatsapp_lead": ("WhatsappLead",),
    "cel.connectors.whatsapp.model.whatsapp_message": ("WhatsappMessage",),
    "cel.connectors.whatsapp.whatsapp_connector": ("WhatsappConnector",),
}, globals())

if TYPE_CHECKING:
    from cel.connectors._common import hash_token as hash_token
    from cel.connectors.cli.cli_connector import CliConnector as CliConnector
    from cel.connectors.cli.model.cli_lead import CliLead as CliLead
    from cel.connectors.cli.model.cli_message import CliMessage as CliMessage
    from cel.connectors.livekit.livekit_connector import LiveKitConnector as LiveKitConnector
    from cel.connectors.livekit.model.livekit_lead import LiveKitLead as LiveKitLead
    from cel.connectors.livekit.model.livekit_message import LiveKitMessage as LiveKitMessage
    from cel.connectors.telegram.model.telegram_attachment import TelegramAttachment as TelegramAttachment
    from cel.connectors.telegram.model.telegram_lead import TelegramLead as TelegramLead
    from cel.connectors.telegram.model.telegram_message import TelegramMessage as TelegramMessage
    from cel.connectors.telegram.telegram_connector import TelegramConnector as TelegramConnector
    from cel.connectors.vapi.model.vapi_lead import VAPILead as VAPILead
    from cel.connectors.vapi.model.vapi_message import VAPIMessage as VAPIMessage
    from cel.connectors.vapi.vapi_connector import VAPIConnector as VAPIConnector
    from cel.connectors.whatsapp.model.whatsapp_attachment import WhatsappAttachment as WhatsappAttachment
    from cel.connectors.whatsapp.model.whatsapp_lead import WhatsappLead as WhatsappLead
    from cel.connectors.whatsapp.model.whatsapp_message import WhatsappMessage as WhatsappMessage
    from cel.connectors.whatsapp.whatsapp_connector import WhatsappConnector as WhatsappConnector
