"""WhatsApp Markdown formatter, text splitter, enhancer and outbound text chunking."""
import pytest

from cel.connectors.cli.model.cli_lead import CliLead
from cel.connectors.telegram.model.telegram_lead import TelegramLead
from cel.connectors.whatsapp.model.whatsapp_lead import WhatsappLead
from cel.connectors.whatsapp.whatsapp_connector import WhatsappConnector
from cel.gateway.model.conversation_lead import ConversationLead
from cel.gateway.model.outgoing import (
    OutgoingButtonsMessage,
    OutgoingLinkMessage,
    OutgoingSelectMessage,
    OutgoingTextMessage,
)
from cel.message_enhancers.whatsapp_markdown_enhancer import (
    WhatsAppMarkdownEnhancer,
    format_whatsapp_markdown,
    split_whatsapp_text,
)
from cel.testing import FakeGraphAPI


def whatsapp_lead() -> WhatsappLead:
    return WhatsappLead(phone="5491155550000", connector_name="whatsapp:abcd1234")


# --- format_whatsapp_markdown: conversions -------------------------------------

@pytest.mark.parametrize("markdown, expected", [
    ("**bold**", "*bold*"),
    ("__bold__", "*bold*"),
    ("This is **very** important", "This is *very* important"),
    ("**one** and **two**", "*one* and *two*"),
    ("__Bold Text__ here", "*Bold Text* here"),
    ("***both***", "*_both_*"),
    ("___both___", "*_both_*"),
    ("**Note:** read this", "*Note:* read this"),
    ("~~strikethrough~~", "~strikethrough~"),
    ("Price ~~$20~~ $10", "Price ~$20~ $10"),
])
def test_bold_and_strikethrough(markdown, expected):
    assert format_whatsapp_markdown(markdown) == expected


@pytest.mark.parametrize("text", [
    "_italic_",
    "*italic*",
    "*already WhatsApp bold* and _italic_",
    "~already strike~",
    "Some *nested _mix_* here",
])
def test_whatsapp_native_emphasis_is_preserved(text):
    assert format_whatsapp_markdown(text) == text


@pytest.mark.parametrize("markdown, expected", [
    ("# Title", "*Title*"),
    ("## Subtitle", "*Subtitle*"),
    ("###### Deep", "*Deep*"),
    ("### Closed heading ###", "*Closed heading*"),
    ("## **Bold** heading", "*Bold heading*"),
    ("# **Whole heading bold**", "*Whole heading bold*"),
    ("## Using *this* word", "*Using _this_ word*"),
    ("# C# tips", "*C# tips*"),
    ("   ## Indented", "*Indented*"),
])
def test_headings_become_bold_lines(markdown, expected):
    assert format_whatsapp_markdown(markdown) == expected


@pytest.mark.parametrize("text", ["#hashtag", "#1 priority", "#"])
def test_hash_without_heading_syntax_is_untouched(text):
    assert format_whatsapp_markdown(text) == text


@pytest.mark.parametrize("markdown, expected", [
    ("[Cel docs](https://example.com/docs)", "Cel docs (https://example.com/docs)"),
    ("[https://example.com](https://example.com)", "https://example.com"),
    ("[example.com](https://example.com/)", "https://example.com/"),
    ("[](https://example.com)", "https://example.com"),
    ("[**Docs**](https://example.com)", "*Docs* (https://example.com)"),
    ("[Docs](https://example.com \"Title\")", "Docs (https://example.com)"),
    ("![Logo](https://example.com/logo_v2.png)", "Logo (https://example.com/logo_v2.png)"),
    ("[Foo](https://en.wikipedia.org/wiki/Foo_(bar)) done",
     "Foo (https://en.wikipedia.org/wiki/Foo_(bar)) done"),
    ("Write to [us](mailto:hello_team@example.com)", "Write to us (mailto:hello_team@example.com)"),
    ("<https://example.com/a_b>", "https://example.com/a_b"),
    ("[not a link](relative/path)", "[not a link](relative/path)"),
])
def test_links(markdown, expected):
    assert format_whatsapp_markdown(markdown) == expected


@pytest.mark.parametrize("markdown, expected", [
    ("* item", "- item"),
    ("+ item", "- item"),
    ("- item", "- item"),
    ("* first\n* second\n* third", "- first\n- second\n- third"),
    ("* parent\n  * child", "- parent\n  - child"),
    ("* **Name**: Ana", "- *Name*: Ana"),
    ("* item with *emphasis*", "- item with *emphasis*"),
    ("1. first\n2. second", "1. first\n2. second"),
    ("> quoted **text**", "> quoted *text*"),
])
def test_lists_and_quotes(markdown, expected):
    assert format_whatsapp_markdown(markdown) == expected


@pytest.mark.parametrize("rule", ["***", "* * *", "___", "---", "- - -"])
def test_horizontal_rules_become_dashes(rule):
    assert format_whatsapp_markdown(f"above\n{rule}\nbelow") == "above\n---\nbelow"


def test_combined_llm_reply():
    markdown = (
        "## Your order\n"
        "\n"
        "Here is a **summary** of your order:\n"
        "\n"
        "* **Item**: Coffee beans\n"
        "* **Price**: ~~$20~~ $15\n"
        "* Tracking: [track it](https://shop.example.com/track?id=a_b_1)\n"
        "\n"
        "Use code `SAVE_10` at checkout."
    )
    assert format_whatsapp_markdown(markdown) == (
        "*Your order*\n"
        "\n"
        "Here is a *summary* of your order:\n"
        "\n"
        "- *Item*: Coffee beans\n"
        "- *Price*: ~$20~ $15\n"
        "- Tracking: track it (https://shop.example.com/track?id=a_b_1)\n"
        "\n"
        "Use code `SAVE_10` at checkout."
    )


# --- format_whatsapp_markdown: protections ---------------------------------------

def test_fenced_code_block_is_untouched_and_language_tag_dropped():
    markdown = (
        "Example:\n"
        "```python\n"
        "def f(**kwargs):\n"
        "    # __init__ ~~x~~ [a](https://b.c)\n"
        "    return a**b * c\n"
        "```\n"
        "Done **now**"
    )
    assert format_whatsapp_markdown(markdown) == (
        "Example:\n"
        "```\n"
        "def f(**kwargs):\n"
        "    # __init__ ~~x~~ [a](https://b.c)\n"
        "    return a**b * c\n"
        "```\n"
        "Done *now*"
    )


def test_fence_without_language_and_tilde_fence():
    assert format_whatsapp_markdown("```\n**x**\n```") == "```\n**x**\n```"
    assert format_whatsapp_markdown("~~~\n# not a heading\n~~~") == "```\n# not a heading\n```"


def test_unclosed_fence_protects_until_the_end():
    assert format_whatsapp_markdown("```js\n**raw**\n# raw") == "```\n**raw**\n# raw\n```"


def test_single_line_triple_backtick_monospace_is_untouched():
    assert format_whatsapp_markdown("Run ```**x**``` now") == "Run ```**x**``` now"


@pytest.mark.parametrize("text", [
    "Use `**kwargs` here",
    "Call `my__private__var`",
    "Type `* item` and `# title`",
    "Link `[a](https://b.c)` raw",
    "Use ``a ` b`` now",
])
def test_inline_code_is_untouched(text):
    assert format_whatsapp_markdown(text) == text


def test_inline_code_next_to_bold():
    assert format_whatsapp_markdown("**`code`** and `x`") == "*`code`* and `x`"


@pytest.mark.parametrize("text", [
    "https://example.com/a_b_c?x=1&y=2",
    "See https://example.com/a_b_c?x=1&y=2 now",
    "https://example.com/path__with__double__underscores",
    "https://example.com/search?q=**stars**&sort=~~x~~",
    "Go to www.example.com/some_page_here.",
    "(see https://example.com/a_(b))",
])
def test_urls_are_untouched(text):
    assert format_whatsapp_markdown(text) == text


def test_bold_around_url():
    assert format_whatsapp_markdown("**https://example.com/a_b**") == "*https://example.com/a_b*"


@pytest.mark.parametrize("text", [
    "snake_case and user_id and MAX_RETRY_COUNT",
    "my__var__name",
    "Price is $10 * 2 = $20",
    "a * b * c",
    "x**2 + y**2",
    "2 ** 10",
    "5*3*2",
    "__init__.py",
    "Call __init__ first",
    "obj.__dict__ and fn.__name__",
    "def __custom__(self)",
    "Email hello_world@example.com",
])
def test_identifiers_and_arithmetic_are_untouched(text):
    assert format_whatsapp_markdown(text) == text


@pytest.mark.parametrize("text", ["", "plain text", "line one\nline two\n", "   ", "\n\n"])
def test_plain_text_is_unchanged(text):
    assert format_whatsapp_markdown(text) == text


def test_formatting_is_idempotent():
    markdown = "# Hi\n* **a** [b](https://c.d/e_f)\n```py\n**x**\n```\n~~y~~ `z`"
    once = format_whatsapp_markdown(markdown)
    assert format_whatsapp_markdown(once) == once


def test_placeholder_like_text_round_trips():
    # Private Use Area characters are used internally as placeholders.
    assert format_whatsapp_markdown("\ue0000\ue001 **x**") == "\ue0000\ue001 *x*"
    assert format_whatsapp_markdown("\ue001 `a` \ue000") == "\ue001 `a` \ue000"


def test_public_namespace_exports():
    from cel.message_enhancers import WhatsAppMarkdownEnhancer as Enhancer
    from cel.message_enhancers import format_whatsapp_markdown as fmt
    from cel.message_enhancers import split_whatsapp_text as split

    assert Enhancer is WhatsAppMarkdownEnhancer
    assert fmt is format_whatsapp_markdown
    assert split is split_whatsapp_text


# --- split_whatsapp_text ---------------------------------------------------------

def test_short_text_is_one_unchanged_chunk():
    assert split_whatsapp_text("hello") == ["hello"]
    text = "x" * 4096
    assert split_whatsapp_text(text) == [text]


def test_empty_text_gives_no_chunks():
    assert split_whatsapp_text("") == []


def test_splits_on_paragraph_boundary():
    first, second = "a" * 30, "b" * 30
    text = f"{first}\nline\n\n{second}"
    assert split_whatsapp_text(text, max_length=40) == [f"{first}\nline", second]


def test_splits_on_line_boundary_when_no_paragraph_fits():
    text = "one two\nthree four\nfive six"
    assert split_whatsapp_text(text, max_length=19) == ["one two\nthree four", "five six"]


def test_splits_on_word_boundary_when_no_line_fits():
    text = "alpha beta gamma delta"
    assert split_whatsapp_text(text, max_length=11) == ["alpha beta", "gamma delta"]


def test_hard_splits_a_token_longer_than_max_length():
    token = "x" * 25
    assert split_whatsapp_text(token, max_length=10) == ["x" * 10, "x" * 10, "x" * 5]


def test_hard_split_then_word_split():
    text = "y" * 12 + " short words"
    assert split_whatsapp_text(text, max_length=10) == ["y" * 10, "yy short", "words"]


def test_chunks_respect_limit_and_keep_all_words_in_order():
    paragraph = " ".join(f"word{i}" for i in range(400))
    text = "\n\n".join([paragraph, "single line\nanother line", paragraph])
    chunks = split_whatsapp_text(text, max_length=500)
    assert all(0 < len(chunk) <= 500 for chunk in chunks)
    assert all(chunk.strip() for chunk in chunks)
    assert " ".join(chunks).split() == text.split()


def test_default_limit_is_whatsapp_limit():
    text = ("Lorem ipsum dolor sit amet. " * 40 + "\n\n") * 10
    chunks = split_whatsapp_text(text)
    assert len(chunks) > 1
    assert all(len(chunk) <= 4096 for chunk in chunks)
    assert " ".join(chunks).split() == text.split()


def test_whitespace_runs_never_produce_empty_chunks():
    text = "a" + " " * 30 + "b" + "\n" * 30 + "c"
    chunks = split_whatsapp_text(text, max_length=10)
    assert chunks == ["a", "b", "c"]


@pytest.mark.parametrize("max_length", [0, -1, 1.5, "10", None, True])
def test_invalid_max_length_raises(max_length):
    with pytest.raises(ValueError):
        split_whatsapp_text("hello", max_length=max_length)


# --- WhatsAppMarkdownEnhancer ----------------------------------------------------

@pytest.mark.asyncio
async def test_enhancer_formats_whatsapp_leads():
    lead = whatsapp_lead()
    msg = await WhatsAppMarkdownEnhancer()(lead, "# Hi\n**there**", False)

    assert isinstance(msg, OutgoingTextMessage)
    assert msg.content == "*Hi*\n*there*"
    assert msg.lead is lead
    assert msg.is_partial is False


@pytest.mark.asyncio
async def test_enhancer_detects_whatsapp_by_connector_name():
    lead = ConversationLead(connector_name="whatsapp:abcd1234")
    msg = await WhatsAppMarkdownEnhancer()(lead, "**x**")
    assert msg.content == "*x*"


@pytest.mark.asyncio
async def test_enhancer_keeps_is_partial():
    msg = await WhatsAppMarkdownEnhancer()(whatsapp_lead(), "**x**", is_partial=True)
    assert msg.is_partial is True


@pytest.mark.asyncio
@pytest.mark.parametrize("lead", [
    TelegramLead(chat_id="1320141991", connector_name="telegram:abcd"),
    CliLead(),
    ConversationLead(),
], ids=["telegram", "cli", "generic"])
async def test_enhancer_leaves_other_channels_untouched(lead):
    text = "# Hi\n**there**"
    msg = await WhatsAppMarkdownEnhancer()(lead, text)

    assert isinstance(msg, OutgoingTextMessage)
    assert msg.content == text
    assert msg.lead is lead


@pytest.mark.asyncio
async def test_enhancer_formats_every_channel_when_not_whatsapp_only():
    lead = TelegramLead(chat_id="1320141991", connector_name="telegram:abcd")
    msg = await WhatsAppMarkdownEnhancer(whatsapp_only=False)(lead, "**x**")
    assert msg.content == "*x*"


@pytest.mark.asyncio
async def test_enhancer_accepts_custom_formatter():
    msg = await WhatsAppMarkdownEnhancer(formatter=str.upper)(whatsapp_lead(), "hi")
    assert msg.content == "HI"


@pytest.mark.asyncio
async def test_enhance_text_message_keeps_fields():
    lead = whatsapp_lead()
    original = OutgoingTextMessage(content="**x**", lead=lead, metadata={"k": "v"},
                                   is_partial=False, reply_to="wamid.1")
    msg = await WhatsAppMarkdownEnhancer().enhance(original)

    assert type(msg) is OutgoingTextMessage
    assert msg.content == "*x*"
    assert msg.lead is lead
    assert msg.metadata == {"k": "v"}
    assert msg.reply_to == "wamid.1"
    assert msg.is_partial is False
    assert original.content == "**x**"


@pytest.mark.asyncio
async def test_enhance_rich_messages_keeps_type_and_options():
    lead = whatsapp_lead()
    enhancer = WhatsAppMarkdownEnhancer()

    select = await enhancer.enhance(OutgoingSelectMessage(
        lead=lead, content="Pick **one**", options=["**A**", "B"], header="Menu", metadata={"k": 1}))
    buttons = await enhancer.enhance(OutgoingButtonsMessage(
        lead=lead, content="## Confirm", options=["Yes", "No"], footer="**f**"))
    link = await enhancer.enhance(OutgoingLinkMessage(
        lead=lead, content="~~old~~ new", links=[{"text": "Go", "url": "https://x.y/a_b"}]))

    assert type(select) is OutgoingSelectMessage
    assert select.content == "Pick *one*"
    assert select.options == ["**A**", "B"]
    assert select.header == "Menu"
    assert select.metadata == {"k": 1}
    assert type(buttons) is OutgoingButtonsMessage
    assert buttons.content == "*Confirm*"
    assert buttons.options == ["Yes", "No"]
    assert buttons.footer == "**f**"
    assert type(link) is OutgoingLinkMessage
    assert link.content == "~old~ new"
    assert link.links == [{"text": "Go", "url": "https://x.y/a_b"}]


@pytest.mark.asyncio
async def test_enhance_skips_other_channels():
    original = OutgoingTextMessage(content="**x**", lead=CliLead())
    assert await WhatsAppMarkdownEnhancer().enhance(original) is original


# --- WhatsappConnector outbound chunking -----------------------------------------

def make_connector(graph: FakeGraphAPI) -> WhatsappConnector:
    return WhatsappConnector(token="test-access-token", phone_number_id="123456789",
                             base_url=graph.base_url)


@pytest.mark.asyncio
async def test_text_up_to_limit_is_one_message():
    text = "x" * 4096
    async with FakeGraphAPI() as graph:
        connector = make_connector(graph)
        try:
            await connector.send_text_message(whatsapp_lead(), text, reply_to="wamid.q")
        finally:
            await connector._close_session()

        assert graph.texts() == [text]
        assert graph.sent_messages[0].payload["context"] == {"message_id": "wamid.q"}


@pytest.mark.asyncio
async def test_long_text_is_sent_as_ordered_chunks():
    paragraphs = [f"Paragraph {i}: " + "lorem ipsum " * 150 for i in range(5)]
    text = "\n\n".join(paragraphs)
    assert len(text) > 4096

    lead = whatsapp_lead()
    async with FakeGraphAPI() as graph:
        connector = make_connector(graph)
        try:
            await connector.send_message(OutgoingTextMessage(content=text, lead=lead, reply_to="wamid.q"))
        finally:
            await connector._close_session()

        sent = graph.sent_messages
        texts = graph.texts()
        assert len(texts) > 1
        assert texts == split_whatsapp_text(text)
        assert all(len(body) <= 4096 for body in texts)
        assert " ".join(texts).split() == text.split()
        assert [call.recipient for call in sent] == [lead.phone] * len(sent)
        assert sent[0].payload["context"] == {"message_id": "wamid.q"}
        assert all("context" not in call.payload for call in sent[1:])


@pytest.mark.asyncio
async def test_long_text_stops_after_a_failed_chunk():
    text = "word " * 2000
    async with FakeGraphAPI() as graph:
        graph.inject_fault("messages", 500, times=1, skip=1)
        connector = make_connector(graph)
        try:
            await connector.send_text_message(whatsapp_lead(), text)
        finally:
            await connector._close_session()

        assert len(split_whatsapp_text(text)) == 3
        assert len(graph.message_calls) == 2
        assert len(graph.sent_messages) == 1
