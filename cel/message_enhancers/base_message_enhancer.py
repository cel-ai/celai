from abc import ABC, abstractmethod

from cel.gateway.model.conversation_lead import ConversationLead
from cel.gateway.model.outgoing.outgoing_message import OutgoingMessage
from cel.gateway.model.outgoing.outgoing_message_text import OutgoingTextMessage


def initial_message(lead: ConversationLead, text: str) -> OutgoingMessage:
    """The message an enhancer chain starts from: the genAI text as a plain text message,
    built exactly as ``DefaultMessageEnhancer`` builds it."""
    return OutgoingTextMessage(lead=lead, content=text)


def enhancer_name(enhancer) -> str:
    return getattr(enhancer, "__qualname__", None) or type(enhancer).__qualname__


def ensure_outgoing_message(result, enhancer) -> OutgoingMessage:
    if not isinstance(result, OutgoingMessage):
        raise TypeError(
            f"Message enhancer {enhancer_name(enhancer)!r} returned {type(result).__name__}; "
            "message enhancers must return an OutgoingMessage"
        )
    return result


class BaseMessageEnhancer(ABC):
    """A composable message enhancer stage.

    A stage receives the ``OutgoingMessage`` built so far and returns the message to send:
    the same object, a modified copy, or another ``OutgoingMessage`` subclass (for example
    an ``OutgoingSelectMessage``). Stages are chained with ``MessageEnhancerPipeline``.

    ```python
        class Signature(BaseMessageEnhancer):
            async def enhance(self, message, is_partial=False):
                if not is_partial and isinstance(message, OutgoingTextMessage):
                    message.content += "\\n-- Sent by Cel.ai"
                return message
    ```

    Every stage also keeps the legacy enhancer contract,
    ``await enhancer(lead, text, is_partial) -> OutgoingMessage``, so a single stage can be
    passed directly as ``MessageGateway(message_enhancer=...)``.

    Plain functions are always treated as legacy ``(lead, text, is_partial)`` enhancers;
    subclass ``BaseMessageEnhancer`` to receive the ``OutgoingMessage`` instead.
    """

    @abstractmethod
    async def enhance(self, message: OutgoingMessage, is_partial: bool = False) -> OutgoingMessage:
        """Return the message to send in place of ``message``."""

    async def __call__(self,
                       lead: ConversationLead,
                       text: str,
                       is_partial: bool = True) -> OutgoingMessage:
        result = await self.enhance(initial_message(lead, text), is_partial)
        return ensure_outgoing_message(result, self)
