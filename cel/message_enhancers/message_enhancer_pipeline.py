import inspect
from typing import Awaitable, Callable, Iterable, Iterator, Sequence, Union

from cel.gateway.model.conversation_lead import ConversationLead
from cel.gateway.model.outgoing.outgoing_message import OutgoingMessage
from cel.message_enhancers.base_message_enhancer import (
    BaseMessageEnhancer,
    enhancer_name,
    ensure_outgoing_message,
)

LegacyMessageEnhancer = Callable[[ConversationLead, str, bool], Awaitable[OutgoingMessage]]
"""The original enhancer contract: ``await enhancer(lead, text, is_partial) -> OutgoingMessage``."""

MessageEnhancerStage = Union[BaseMessageEnhancer, LegacyMessageEnhancer]

MessageEnhancerSpec = Union[MessageEnhancerStage, Sequence[MessageEnhancerStage]]
"""What ``MessageGateway(message_enhancer=...)`` accepts besides ``None``."""


def _message_text(message: OutgoingMessage) -> str:
    content = getattr(message, "content", None)
    return content if isinstance(content, str) else str(message)


class MessageEnhancerPipeline(BaseMessageEnhancer):
    """Runs message enhancers in order, each one receiving the previous one's message.

    Stages can be ``BaseMessageEnhancer`` instances (``OutgoingMessage -> OutgoingMessage``)
    or legacy ``(lead, text, is_partial) -> OutgoingMessage`` callables such as
    ``DefaultMessageEnhancer``, ``SmartMessageEnhancerOpenAI`` or a plain async function.

    - The chain starts from a plain ``OutgoingTextMessage`` holding the genAI text, so an
      empty pipeline behaves like ``DefaultMessageEnhancer``.
    - A legacy stage is called with the message lead, its text ``content`` and
      ``is_partial``. Its result replaces the message; metadata of the previous message is
      kept, with keys set by the stage taking precedence.
    - Every stage receives the same ``is_partial`` flag.
    - A stage that returns anything other than an ``OutgoingMessage`` raises ``TypeError``.

    ```python
        gateway = MessageGateway(
            assistant=ast,
            message_enhancer=[SmartMessageEnhancerOpenAI(), Signature()],
        )
    ```

    A pipeline is itself a ``BaseMessageEnhancer``, so pipelines can be nested.
    """

    def __init__(self, enhancers: Iterable[MessageEnhancerStage] = ()):
        self._stages: list[MessageEnhancerStage] = []
        for enhancer in enhancers:
            self.add(enhancer)

    def add(self, enhancer: MessageEnhancerStage) -> "MessageEnhancerPipeline":
        """Append a stage and return the pipeline, so calls can be chained."""
        if not callable(enhancer):
            raise TypeError(
                f"Message enhancer {enhancer_name(enhancer)!r} is not callable; expected a "
                "BaseMessageEnhancer or an async (lead, text, is_partial) callable"
            )
        self._stages.append(enhancer)
        return self

    @property
    def stages(self) -> tuple[MessageEnhancerStage, ...]:
        return tuple(self._stages)

    def __len__(self) -> int:
        return len(self._stages)

    def __iter__(self) -> Iterator[MessageEnhancerStage]:
        return iter(self._stages)

    def __repr__(self) -> str:
        names = ", ".join(enhancer_name(stage) for stage in self._stages)
        return f"{type(self).__name__}([{names}])"

    async def enhance(self, message: OutgoingMessage, is_partial: bool = False) -> OutgoingMessage:
        ensure_outgoing_message(message, self)
        for stage in self._stages:
            message = await self._run_stage(stage, message, is_partial)
        return message

    @staticmethod
    async def _run_stage(stage: MessageEnhancerStage,
                         message: OutgoingMessage,
                         is_partial: bool) -> OutgoingMessage:
        if isinstance(stage, BaseMessageEnhancer):
            return ensure_outgoing_message(await stage.enhance(message, is_partial), stage)

        result = stage(message.lead, _message_text(message), is_partial)
        if inspect.isawaitable(result):
            result = await result
        result = ensure_outgoing_message(result, stage)

        if result is not message and message.metadata:
            result.metadata = {**message.metadata, **(result.metadata or {})}
        return result
