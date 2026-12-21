"""Text-to-speech / speech-to-text providers used by voice-capable connectors."""
from typing import TYPE_CHECKING

from cel._lazy import lazy_exports

__all__ = [
    "BaseVoiceProvider",
    "DeepgramAdapter",
    "ElevenLabsAdapter",
]

__getattr__, __dir__ = lazy_exports(__name__, {
    "cel.voice.base_voice_provider": ("BaseVoiceProvider",),
    "cel.voice.deepgram_adapter": ("DeepgramAdapter",),
    "cel.voice.elevenlabs_adapter": ("ElevenLabsAdapter",),
}, globals())

if TYPE_CHECKING:
    from cel.voice.base_voice_provider import BaseVoiceProvider as BaseVoiceProvider
    from cel.voice.deepgram_adapter import DeepgramAdapter as DeepgramAdapter
    from cel.voice.elevenlabs_adapter import ElevenLabsAdapter as ElevenLabsAdapter
