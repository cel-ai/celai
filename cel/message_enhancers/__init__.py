"""Rewrite outgoing messages before they reach the user (e.g. split, format, enrich)."""
from typing import TYPE_CHECKING

from cel._lazy import lazy_exports

__all__ = [
    "DefaultMessageEnhancer",
    "SmartMessageEnhancerOpenAI",
]

__getattr__, __dir__ = lazy_exports(__name__, {
    "cel.message_enhancers.default_message_enhancer": ("DefaultMessageEnhancer",),
    "cel.message_enhancers.smart_message_enhancer_openai": ("SmartMessageEnhancerOpenAI",),
}, globals())

if TYPE_CHECKING:
    from cel.message_enhancers.default_message_enhancer import DefaultMessageEnhancer as DefaultMessageEnhancer
    from cel.message_enhancers.smart_message_enhancer_openai import (
        SmartMessageEnhancerOpenAI as SmartMessageEnhancerOpenAI,
    )
