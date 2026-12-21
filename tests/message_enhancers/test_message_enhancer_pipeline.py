"""Composable message enhancers: MessageEnhancerPipeline, BaseMessageEnhancer and the
MessageGateway(message_enhancer=...) forms they add next to single legacy enhancers."""
import json

import pytest

from cel.assistants.stream_content_chunk import StreamContentChunk
from cel.gateway.message_gateway import MessageGateway, StreamMode
from cel.gateway.model.base_connector import BaseConnector
from cel.gateway.model.conversation_lead import ConversationLead
from cel.gateway.model.message import Message
from cel.gateway.model.outgoing import (
    OutgoingLinkMessage,
    OutgoingMessage,
    OutgoingSelectMessage,
    OutgoingTextMessage,
)
from cel.message_enhancers.base_message_enhancer import BaseMessageEnhancer
from cel.message_enhancers.default_message_enhancer import DefaultMessageEnhancer
from cel.message_enhancers.message_enhancer_pipeline import MessageEnhancerPipeline


# --- test doubles -------------------------------------------------------------

class RecordingConnector(BaseConnector):
    def __init__(self):
        self.sent: list[OutgoingMessage] = []
        self.gateway = None

    def name(self):
        return "recording"

    def get_router(self):
        return None

    def set_gateway(self, gateway):
        self.gateway = gateway

    async def send_typing_action(self, lead):
        pass

    async def send_message(self, message):
        self.sent.append(message)

    async def send_text_message(self, lead, text, metadata={}, is_partial=True):
        self.sent.append(OutgoingTextMessage(content=text, lead=lead))


class FakeMessage(Message):
    def is_voice_message(self):
        return False


class ReplyAssistant:
    def __init__(self, reply):
        self.reply = reply

    async def call_event(self, event_name, lead, message):
        return None

    async def new_message(self, message, local_state):
        yield StreamContentChunk(content=self.reply, is_partial=False)


class Tag(BaseMessageEnhancer):
    """Appends a tag to the message content and records the calls it receives."""

    def __init__(self, tag, log=None):
        self.tag = tag
        self.log = log if log is not None else []

    async def enhance(self, message, is_partial=False):
        self.log.append((self.tag, type(message).__name__, is_partial))
        message.content += f"[{self.tag}]"
        return message


class Upper(BaseMessageEnhancer):
    async def enhance(self, message, is_partial=False):
        message.content = message.content.upper()
        return message


class AddMetadata(BaseMessageEnhancer):
    def __init__(self, **metadata):
        self.metadata = metadata

    async def enhance(self, message, is_partial=False):
        message.metadata = {**(message.metadata or {}), **self.metadata}
        return message


class ReturnsText(BaseMessageEnhancer):
    async def enhance(self, message, is_partial=False):
        return "not a message"


async def legacy_select(lead, text, is_partial=True):
    """A legacy enhancer that turns any text into a select message."""
    return OutgoingSelectMessage(lead=lead, content=text, options=["Yes", "No"])


async def legacy_none(lead, text, is_partial=True):
    return None


def lead():
    return ConversationLead(connector_name="test")


@pytest.fixture
def connector():
    return RecordingConnector()


def make_gateway(connector, message_enhancer=None, reply="Hello there."):
    gateway = MessageGateway(assistant=ReplyAssistant(reply), message_enhancer=message_enhancer)
    gateway.register_connector(connector)
    return gateway


def src_message(connector, text="hi"):
    return FakeMessage(lead=ConversationLead(connector=connector), text=text)


# --- MessageEnhancerPipeline --------------------------------------------------

@pytest.mark.asyncio
async def test_empty_pipeline_builds_the_same_message_as_default_enhancer():
    the_lead = lead()

    expected = await DefaultMessageEnhancer()(the_lead, "Hello", False)
    result = await MessageEnhancerPipeline()(the_lead, "Hello", False)

    assert type(result) is OutgoingTextMessage
    assert result.lead is the_lead
    for attribute in ("type", "content", "metadata", "attachments", "is_partial", "is_private", "reply_to"):
        assert getattr(result, attribute) == getattr(expected, attribute)


@pytest.mark.asyncio
async def test_stages_run_in_order():
    calls = []
    pipeline = MessageEnhancerPipeline([Tag("a", calls), Tag("b", calls), Tag("c", calls)])

    result = await pipeline(lead(), "x", False)

    assert result.content == "x[a][b][c]"
    assert [tag for tag, _, _ in calls] == ["a", "b", "c"]


@pytest.mark.asyncio
async def test_legacy_enhancers_receive_lead_current_text_and_is_partial():
    seen = []

    async def first(the_lead, text, is_partial):
        seen.append(("first", the_lead, text, is_partial))
        return OutgoingTextMessage(lead=the_lead, content=text + " one")

    async def second(the_lead, text, is_partial):
        seen.append(("second", the_lead, text, is_partial))
        return OutgoingTextMessage(lead=the_lead, content=text + " two")

    the_lead = lead()
    result = await MessageEnhancerPipeline([first, second])(the_lead, "zero", True)

    assert result.content == "zero one two"
    assert seen == [("first", the_lead, "zero", True), ("second", the_lead, "zero one", True)]


@pytest.mark.asyncio
async def test_formatter_before_legacy_enhancer_returning_a_rich_message():
    the_lead = lead()
    pipeline = MessageEnhancerPipeline([Upper(), legacy_select])

    result = await pipeline(the_lead, "do you agree?", False)

    assert isinstance(result, OutgoingSelectMessage)
    assert result.content == "DO YOU AGREE?"
    assert result.options == ["Yes", "No"]
    assert result.lead is the_lead


@pytest.mark.asyncio
async def test_formatter_after_legacy_enhancer_keeps_the_rich_message_subclass():
    calls = []
    pipeline = MessageEnhancerPipeline([legacy_select, Tag("formatted", calls)])

    result = await pipeline(lead(), "do you agree?", False)

    assert type(result) is OutgoingSelectMessage
    assert result.content == "do you agree?[formatted]"
    assert result.options == ["Yes", "No"]
    assert calls == [("formatted", "OutgoingSelectMessage", False)]


@pytest.mark.asyncio
async def test_link_message_flows_through_formatter_stages():
    async def legacy_link(the_lead, text, is_partial):
        return OutgoingLinkMessage(lead=the_lead, content=text,
                                   links=[{"text": "Docs", "url": "https://example.com"}])

    result = await MessageEnhancerPipeline([legacy_link, Upper()])(lead(), "read this", False)

    assert type(result) is OutgoingLinkMessage
    assert result.content == "READ THIS"
    assert result.links == [{"text": "Docs", "url": "https://example.com"}]


@pytest.mark.asyncio
async def test_metadata_survives_a_legacy_stage_that_builds_a_new_message():
    async def legacy_with_metadata(the_lead, text, is_partial):
        return OutgoingTextMessage(lead=the_lead, content=text, metadata={"b": "stage", "shared": "stage"})

    pipeline = MessageEnhancerPipeline([
        AddMetadata(a="before", shared="before"),
        DefaultMessageEnhancer(),
        legacy_with_metadata,
    ])

    result = await pipeline(lead(), "hello", False)

    assert result.metadata == {"a": "before", "b": "stage", "shared": "stage"}


@pytest.mark.asyncio
async def test_lead_is_preserved_across_stages():
    the_lead = lead()
    pipeline = MessageEnhancerPipeline([Upper(), DefaultMessageEnhancer(), legacy_select, Tag("t")])

    result = await pipeline(the_lead, "hello", False)

    assert result.lead is the_lead


@pytest.mark.asyncio
@pytest.mark.parametrize("is_partial", [True, False])
async def test_is_partial_reaches_every_stage(is_partial):
    seen = []

    async def legacy(the_lead, text, partial):
        seen.append(("legacy", partial))
        return OutgoingTextMessage(lead=the_lead, content=text)

    class Modern(BaseMessageEnhancer):
        async def enhance(self, message, is_partial=False):
            seen.append(("modern", is_partial))
            return message

    pipeline = MessageEnhancerPipeline([Modern(), legacy, MessageEnhancerPipeline([Modern()])])
    await pipeline(lead(), "hello", is_partial)

    assert seen == [("modern", is_partial), ("legacy", is_partial), ("modern", is_partial)]


@pytest.mark.asyncio
async def test_enhance_accepts_an_existing_message():
    the_lead = lead()
    message = OutgoingSelectMessage(lead=the_lead, content="pick", options=["A", "B"], metadata={"k": "v"})

    result = await MessageEnhancerPipeline([Tag("t")]).enhance(message, is_partial=False)

    assert result is message
    assert result.content == "pick[t]"
    assert result.metadata == {"k": "v"}


@pytest.mark.asyncio
async def test_pipelines_can_be_nested():
    inner = MessageEnhancerPipeline([Tag("inner-1"), Tag("inner-2")])
    outer = MessageEnhancerPipeline([Tag("outer-1"), inner, Tag("outer-2")])

    result = await outer(lead(), "x", False)

    assert result.content == "x[outer-1][inner-1][inner-2][outer-2]"


@pytest.mark.asyncio
async def test_sync_legacy_callable_is_supported():
    def sync_enhancer(the_lead, text, is_partial):
        return OutgoingTextMessage(lead=the_lead, content=f"<{text}>")

    result = await MessageEnhancerPipeline([sync_enhancer])(lead(), "x", False)

    assert result.content == "<x>"


@pytest.mark.asyncio
async def test_legacy_stage_returning_non_message_raises_type_error_naming_it():
    pipeline = MessageEnhancerPipeline([Upper(), legacy_none])

    with pytest.raises(TypeError, match=r"'legacy_none' returned NoneType"):
        await pipeline(lead(), "hello", False)


@pytest.mark.asyncio
async def test_modern_stage_returning_non_message_raises_type_error_naming_it():
    pipeline = MessageEnhancerPipeline([ReturnsText()])

    with pytest.raises(TypeError, match=r"'ReturnsText' returned str"):
        await pipeline(lead(), "hello", False)


@pytest.mark.asyncio
async def test_stage_after_failing_stage_does_not_run():
    calls = []
    pipeline = MessageEnhancerPipeline([legacy_none, Tag("never", calls)])

    with pytest.raises(TypeError):
        await pipeline(lead(), "hello", False)
    assert calls == []


def test_add_appends_stages_and_chains():
    first, second = Tag("1"), Tag("2")
    pipeline = MessageEnhancerPipeline()

    assert pipeline.add(first).add(second) is pipeline
    assert pipeline.stages == (first, second)
    assert list(pipeline) == [first, second]
    assert len(pipeline) == 2


def test_pipeline_copies_the_stage_list():
    stages = [Tag("1")]
    pipeline = MessageEnhancerPipeline(stages)
    pipeline.add(Tag("2"))

    assert len(stages) == 1


@pytest.mark.parametrize("not_an_enhancer", [42, "text", object()])
def test_non_callable_stage_is_rejected(not_an_enhancer):
    with pytest.raises(TypeError, match="is not callable"):
        MessageEnhancerPipeline([not_an_enhancer])
    with pytest.raises(TypeError, match="is not callable"):
        MessageEnhancerPipeline().add(not_an_enhancer)


def test_repr_lists_stage_names():
    pipeline = MessageEnhancerPipeline([Upper(), legacy_select])

    assert repr(pipeline) == "MessageEnhancerPipeline([Upper, legacy_select])"


# --- BaseMessageEnhancer ------------------------------------------------------

def test_base_message_enhancer_requires_enhance():
    with pytest.raises(TypeError):
        BaseMessageEnhancer()


@pytest.mark.asyncio
async def test_single_stage_keeps_the_legacy_call_contract():
    the_lead = lead()

    result = await Upper()(the_lead, "hello", False)

    assert type(result) is OutgoingTextMessage
    assert result.content == "HELLO"
    assert result.lead is the_lead


@pytest.mark.asyncio
async def test_single_stage_called_legacy_style_validates_its_result():
    with pytest.raises(TypeError, match="'ReturnsText' returned str"):
        await ReturnsText()(lead(), "hello", False)


# --- MessageGateway(message_enhancer=...) -------------------------------------

def test_gateway_defaults_to_default_message_enhancer(connector):
    gateway = make_gateway(connector)

    assert type(gateway.message_enhancer) is DefaultMessageEnhancer


@pytest.mark.parametrize("enhancer", [
    DefaultMessageEnhancer(),
    legacy_select,
    Upper(),
    MessageEnhancerPipeline(),
    MessageEnhancerPipeline([Upper()]),
])
def test_gateway_keeps_single_enhancers_and_pipelines_as_given(connector, enhancer):
    gateway = make_gateway(connector, message_enhancer=enhancer)

    assert gateway.message_enhancer is enhancer


@pytest.mark.parametrize("sequence_type", [list, tuple])
def test_gateway_wraps_a_sequence_in_a_pipeline(connector, sequence_type):
    stages = [Upper(), legacy_select, Tag("t")]

    gateway = make_gateway(connector, message_enhancer=sequence_type(stages))

    assert isinstance(gateway.message_enhancer, MessageEnhancerPipeline)
    assert gateway.message_enhancer.stages == tuple(stages)


@pytest.mark.parametrize("invalid", [42, "enhancer", object()])
def test_gateway_rejects_invalid_enhancers(connector, invalid):
    with pytest.raises(TypeError):
        make_gateway(connector, message_enhancer=invalid)


@pytest.mark.asyncio
async def test_gateway_uses_default_enhancer_when_none(connector):
    gateway = make_gateway(connector)

    await gateway.dispatch_outgoing_genai_message(src_message(connector), "Hello", is_partial=False)

    assert len(connector.sent) == 1
    assert type(connector.sent[0]) is OutgoingTextMessage
    assert connector.sent[0].content == "Hello"


@pytest.mark.asyncio
async def test_gateway_calls_custom_legacy_enhancer(connector):
    calls = []

    async def custom(the_lead, text, is_partial):
        calls.append((the_lead, text, is_partial))
        return OutgoingTextMessage(lead=the_lead, content=f"custom: {text}")

    gateway = make_gateway(connector, message_enhancer=custom)
    message = src_message(connector)

    await gateway.dispatch_outgoing_genai_message(message, "Hello", is_partial=True)

    assert calls == [(message.lead, "Hello", True)]
    assert connector.sent[0].content == "custom: Hello"


@pytest.mark.asyncio
async def test_gateway_with_empty_list_sends_plain_text(connector):
    gateway = make_gateway(connector, message_enhancer=[])

    await gateway.dispatch_outgoing_genai_message(src_message(connector), "Hello", is_partial=False)

    assert type(connector.sent[0]) is OutgoingTextMessage
    assert connector.sent[0].content == "Hello"


@pytest.mark.asyncio
async def test_gateway_list_runs_stages_in_order_and_sends_rich_message(connector):
    calls = []
    gateway = make_gateway(connector, message_enhancer=[Upper(), legacy_select, Tag("footer", calls)])

    await gateway.dispatch_outgoing_genai_message(src_message(connector), "agree?", is_partial=False)

    sent = connector.sent[0]
    assert type(sent) is OutgoingSelectMessage
    assert sent.content == "AGREE?[footer]"
    assert sent.options == ["Yes", "No"]
    assert calls == [("footer", "OutgoingSelectMessage", False)]


@pytest.mark.asyncio
@pytest.mark.parametrize("is_partial", [True, False])
async def test_gateway_propagates_is_partial_to_pipeline_stages(connector, is_partial):
    calls = []
    gateway = make_gateway(connector, message_enhancer=[Tag("a", calls), Tag("b", calls)])

    await gateway.dispatch_outgoing_genai_message(src_message(connector), "x", is_partial=is_partial)

    assert [partial for _, _, partial in calls] == [is_partial, is_partial]


@pytest.mark.asyncio
async def test_gateway_surfaces_the_type_error_of_a_bad_stage(connector):
    gateway = make_gateway(connector, message_enhancer=[Upper(), legacy_none])

    with pytest.raises(TypeError, match="'legacy_none' returned NoneType"):
        await gateway.dispatch_outgoing_genai_message(src_message(connector), "x", is_partial=False)
    assert connector.sent == []


@pytest.mark.asyncio
async def test_process_message_delivers_the_pipeline_result(connector):
    gateway = make_gateway(connector, message_enhancer=[Upper(), Tag("done")], reply="Hello there.")

    async for _ in gateway.process_message(src_message(connector), mode=StreamMode.FULL):
        pass

    assert [message.content for message in connector.sent] == ["HELLO THERE.[done]"]


# --- MessageGateway.register_enhancer -----------------------------------------

def test_register_enhancer_replaces_the_default_enhancer(connector):
    gateway = make_gateway(connector)
    stage = Upper()

    pipeline = gateway.register_enhancer(stage)

    assert gateway.message_enhancer is pipeline
    assert pipeline.stages == (stage,)


def test_register_enhancer_keeps_a_custom_single_enhancer_first(connector):
    gateway = make_gateway(connector, message_enhancer=legacy_select)
    stage = Tag("t")

    pipeline = gateway.register_enhancer(stage)

    assert pipeline.stages == (legacy_select, stage)


def test_register_enhancer_appends_to_an_existing_pipeline(connector):
    stages = [Upper()]
    gateway = make_gateway(connector, message_enhancer=stages)
    pipeline = gateway.message_enhancer
    stage = Tag("t")

    assert gateway.register_enhancer(stage) is pipeline
    assert pipeline.stages == (stages[0], stage)
    assert len(stages) == 1


def test_register_enhancer_rejects_non_callables(connector):
    gateway = make_gateway(connector)

    with pytest.raises(TypeError):
        gateway.register_enhancer(42)


@pytest.mark.asyncio
async def test_registered_enhancers_run_on_dispatch(connector):
    gateway = make_gateway(connector)
    gateway.register_enhancer(legacy_select)
    gateway.register_enhancer(Tag("t"))

    await gateway.dispatch_outgoing_genai_message(src_message(connector), "agree?", is_partial=False)

    assert type(connector.sent[0]) is OutgoingSelectMessage
    assert connector.sent[0].content == "agree?[t]"


# --- SmartMessageEnhancerOpenAI inside a pipeline (offline) ---------------------

class FakeLLMReply:
    def __init__(self, content):
        self.content = content


class FakeLLM:
    def __init__(self, reply: dict):
        self.reply = reply
        self.calls = 0

    async def ainvoke(self, messages):
        self.calls += 1
        return FakeLLMReply(json.dumps(self.reply))


@pytest.fixture
def smart_enhancer(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    from cel.message_enhancers.smart_message_enhancer_openai import SmartMessageEnhancerOpenAI

    enhancer = SmartMessageEnhancerOpenAI()
    enhancer.llm = FakeLLM({"type": "select", "content": "Pick a coin", "options": ["BTC", "ETH"]})
    return enhancer


@pytest.mark.asyncio
async def test_smart_enhancer_result_is_formatted_by_a_later_stage(smart_enhancer):
    pipeline = MessageEnhancerPipeline([smart_enhancer, Tag("footer")])

    result = await pipeline(lead(), "Which coin? BTC or ETH", False)

    assert type(result) is OutgoingSelectMessage
    assert result.options == ["BTC", "ETH"]
    assert result.content == "Pick a coin[footer]"
    assert smart_enhancer.llm.calls == 1


@pytest.mark.asyncio
async def test_smart_enhancer_skips_partial_messages_inside_a_pipeline(smart_enhancer):
    pipeline = MessageEnhancerPipeline([Upper(), smart_enhancer])

    result = await pipeline(lead(), "partial text", True)

    assert type(result) is OutgoingTextMessage
    assert result.content == "PARTIAL TEXT"
    assert smart_enhancer.llm.calls == 0


# --- public namespace ---------------------------------------------------------

def test_public_namespace_exports_pipeline_types():
    from cel.message_enhancers import BaseMessageEnhancer as PublicBase
    from cel.message_enhancers import MessageEnhancerPipeline as PublicPipeline

    assert PublicPipeline is MessageEnhancerPipeline
    assert PublicBase is BaseMessageEnhancer
