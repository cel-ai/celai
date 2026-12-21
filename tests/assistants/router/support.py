"""Offline doubles for router tests: a lead, a message, and a streaming assistant
that writes history in the LangChain-serialized format MacawAssistant uses."""
from cel.assistants.base_assistant import BaseAssistant
from cel.assistants.router.decision_models import (
    BoolAnswer,
    ChoiceAnswer,
    DecisionResult,
    ScoreAnswer,
)
from cel.assistants.stream_content_chunk import StreamContentChunk
from cel.gateway.model.conversation_lead import ConversationLead
from cel.gateway.model.message import Message


class FakeLead(ConversationLead):
    def __init__(self, session_id="session-1", connector=None):
        super().__init__(connector_name="fake", connector=connector)
        self.session_id = session_id

    def get_session_id(self):
        return self.session_id


class FakeMessage(Message):
    def is_voice_message(self):
        return False


def lc_entry(role: str, text: str) -> dict:
    cls = {"human": "HumanMessage", "ai": "AIMessage", "system": "SystemMessage", "tool": "ToolMessage"}[role]
    kwargs = {"content": text, "type": role}
    if role == "tool":
        kwargs["tool_call_id"] = "call-1"
    return {"lc": 1, "type": "constructor", "id": ["langchain", "schema", "messages", cls], "kwargs": kwargs}


class FakeAssistant(BaseAssistant):
    """Streams ``reply`` in ``chunks`` pieces and records every call.

    ``on_turn(assistant, message)`` runs before streaming, like a tool call would.
    """

    def __init__(self, name, description=None, reply=None, chunks=2, on_turn=None, **kwargs):
        super().__init__(name=name, description=description or f"{name} description", **kwargs)
        self.reply = reply or f"Hello from {name}."
        self.chunks = chunks
        self.on_turn = on_turn
        self.calls = []

    async def new_message(self, message, local_state={}):
        self.calls.append(("new_message", message.text))
        session_id = message.lead.get_session_id()
        await self._history_store.append_to_history(session_id, lc_entry("human", message.text))
        if self.on_turn is not None:
            await self.on_turn(self, message)
        size = max(1, len(self.reply) // self.chunks)
        pieces = [self.reply[i:i + size] for i in range(0, len(self.reply), size)]
        for i, piece in enumerate(pieces):
            yield StreamContentChunk(content=piece, is_partial=i < len(pieces) - 1)
        await self._history_store.append_to_history(session_id, lc_entry("ai", self.reply))

    async def blend(self, lead, text, history_length=None):
        self.calls.append(("blend", text))
        return f"{self.name}: {text}"

    async def process_client_command(self, lead, command, args):
        yield "Command not found"

    async def append_message_to_history(self, lead, message, role="assistant"):
        self.calls.append(("append", message, role))


def message(text, lead=None):
    return FakeMessage(lead=lead or FakeLead(), text=text)


async def collect(stream) -> list:
    return [chunk async for chunk in stream]


class FakeDecisionAdapter:
    """Returns a fixed ``DecisionResult`` (or raises ``error``) and records the request."""

    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.requests = []

    async def decide(self, state, questions, *, timeout=None):
        self.requests.append({"state": state, "questions": dict(questions), "timeout": timeout})
        if self.error is not None:
            raise self.error
        return self.result


def decision_result(choice: dict, continuation=None, frustration=None, refused=False) -> DecisionResult:
    answers = {"target_agent": ChoiceAnswer(value=max(choice, key=choice.get), probabilities=choice, refused=refused)}
    if continuation is not None:
        answers["is_continuation"] = BoolAnswer(probability=continuation)
    if frustration is not None:
        answers["frustration"] = ScoreAnswer(value=0.0, level=0, label=None, probabilities=frustration)
    return DecisionResult(answers=answers)
