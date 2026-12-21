from typing import TYPE_CHECKING

from cel._lazy import lazy_exports

__all__ = [
    "BackgroundTasksDispatcher",
    "Document",
    "DocumentURL",
    "Image",
    "InMemoryDeduplicator",
    "ListItem",
    "MessageDeduplicator",
    "NoOpDeduplicator",
    "RedisDeduplicator",
    "RedisStreamDispatcher",
    "ReplyButton",
    "TaskDispatcher",
    "Text",
    "Video",
    "WhatsAppMediaError",
    "WhatsappAttachment",
    "WhatsappConnector",
    "WhatsappLead",
    "WhatsappMessage",
    "delete_media",
    "download_media",
    "extract_wamid",
    "query_media_url",
    "upload_media",
]

__getattr__, __dir__ = lazy_exports(__name__, {
    "cel.connectors.whatsapp.components.document": ("Document",),
    "cel.connectors.whatsapp.components.document_url": ("DocumentURL",),
    "cel.connectors.whatsapp.components.image": ("Image",),
    "cel.connectors.whatsapp.components.list_item": ("ListItem",),
    "cel.connectors.whatsapp.components.reply_button": ("ReplyButton",),
    "cel.connectors.whatsapp.components.text": ("Text",),
    "cel.connectors.whatsapp.components.video": ("Video",),
    "cel.connectors.whatsapp.deduplication": (
        "InMemoryDeduplicator",
        "MessageDeduplicator",
        "NoOpDeduplicator",
        "RedisDeduplicator",
        "extract_wamid",
    ),
    "cel.connectors.whatsapp.dispatcher": (
        "BackgroundTasksDispatcher",
        "RedisStreamDispatcher",
        "TaskDispatcher",
    ),
    "cel.connectors.whatsapp.exceptions": ("WhatsAppMediaError",),
    "cel.connectors.whatsapp.model.media_utils": (
        "delete_media",
        "download_media",
        "query_media_url",
        "upload_media",
    ),
    "cel.connectors.whatsapp.model.whatsapp_attachment": ("WhatsappAttachment",),
    "cel.connectors.whatsapp.model.whatsapp_lead": ("WhatsappLead",),
    "cel.connectors.whatsapp.model.whatsapp_message": ("WhatsappMessage",),
    "cel.connectors.whatsapp.whatsapp_connector": ("WhatsappConnector",),
}, globals())

if TYPE_CHECKING:
    from cel.connectors.whatsapp.components.document import Document as Document
    from cel.connectors.whatsapp.components.document_url import DocumentURL as DocumentURL
    from cel.connectors.whatsapp.components.image import Image as Image
    from cel.connectors.whatsapp.components.list_item import ListItem as ListItem
    from cel.connectors.whatsapp.components.reply_button import ReplyButton as ReplyButton
    from cel.connectors.whatsapp.components.text import Text as Text
    from cel.connectors.whatsapp.components.video import Video as Video
    from cel.connectors.whatsapp.deduplication import InMemoryDeduplicator as InMemoryDeduplicator
    from cel.connectors.whatsapp.deduplication import MessageDeduplicator as MessageDeduplicator
    from cel.connectors.whatsapp.deduplication import NoOpDeduplicator as NoOpDeduplicator
    from cel.connectors.whatsapp.deduplication import RedisDeduplicator as RedisDeduplicator
    from cel.connectors.whatsapp.deduplication import extract_wamid as extract_wamid
    from cel.connectors.whatsapp.dispatcher import BackgroundTasksDispatcher as BackgroundTasksDispatcher
    from cel.connectors.whatsapp.dispatcher import RedisStreamDispatcher as RedisStreamDispatcher
    from cel.connectors.whatsapp.dispatcher import TaskDispatcher as TaskDispatcher
    from cel.connectors.whatsapp.exceptions import WhatsAppMediaError as WhatsAppMediaError
    from cel.connectors.whatsapp.model.media_utils import delete_media as delete_media
    from cel.connectors.whatsapp.model.media_utils import download_media as download_media
    from cel.connectors.whatsapp.model.media_utils import query_media_url as query_media_url
    from cel.connectors.whatsapp.model.media_utils import upload_media as upload_media
    from cel.connectors.whatsapp.model.whatsapp_attachment import WhatsappAttachment as WhatsappAttachment
    from cel.connectors.whatsapp.model.whatsapp_lead import WhatsappLead as WhatsappLead
    from cel.connectors.whatsapp.model.whatsapp_message import WhatsappMessage as WhatsappMessage
    from cel.connectors.whatsapp.whatsapp_connector import WhatsappConnector as WhatsappConnector
