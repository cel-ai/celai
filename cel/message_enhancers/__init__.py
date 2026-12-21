"""Rewrite outgoing messages before they reach the user (e.g. split, format, enrich)."""
from typing import TYPE_CHECKING

from cel._lazy import lazy_exports

__all__ = [
    "BaseMessageEnhancer",
    "DefaultMessageEnhancer",
    "MessageEnhancerPipeline",
    "SmartMessageEnhancerOpenAI",
    "WhatsAppMarkdownEnhancer",
    "format_whatsapp_markdown",
    "split_whatsapp_text",
]

__getattr__, __dir__ = lazy_exports(__name__, {
    "cel.message_enhancers.base_message_enhancer": ("BaseMessageEnhancer",),
    "cel.message_enhancers.default_message_enhancer": ("DefaultMessageEnhancer",),
    "cel.message_enhancers.message_enhancer_pipeline": ("MessageEnhancerPipeline",),
    "cel.message_enhancers.smart_message_enhancer_openai": ("SmartMessageEnhancerOpenAI",),
    "cel.message_enhancers.whatsapp_markdown_enhancer": (
        "WhatsAppMarkdownEnhancer",
        "format_whatsapp_markdown",
        "split_whatsapp_text",
    ),
}, globals())

if TYPE_CHECKING:
    from cel.message_enhancers.base_message_enhancer import BaseMessageEnhancer as BaseMessageEnhancer
    from cel.message_enhancers.default_message_enhancer import DefaultMessageEnhancer as DefaultMessageEnhancer
    from cel.message_enhancers.message_enhancer_pipeline import (
        MessageEnhancerPipeline as MessageEnhancerPipeline,
    )
    from cel.message_enhancers.smart_message_enhancer_openai import (
        SmartMessageEnhancerOpenAI as SmartMessageEnhancerOpenAI,
    )
    from cel.message_enhancers.whatsapp_markdown_enhancer import (
        WhatsAppMarkdownEnhancer as WhatsAppMarkdownEnhancer,
    )
    from cel.message_enhancers.whatsapp_markdown_enhancer import (
        format_whatsapp_markdown as format_whatsapp_markdown,
    )
    from cel.message_enhancers.whatsapp_markdown_enhancer import split_whatsapp_text as split_whatsapp_text
