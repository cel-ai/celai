"""
Level 4 · WhatsApp formatting, long replies and enhancer pipelines (offline)
============================================================================

LLMs answer in Markdown, which WhatsApp shows literally, and sometimes write
more than the 4096 characters WhatsApp accepts in one message. This example
runs the real WhatsApp connector against the offline Graph API fake (see
03_whatsapp_offline.py), with a scripted LLM, and prints what reaches the user.

What you learn:
- format_whatsapp_markdown: rewrites Markdown into WhatsApp formatting
  (**bold** -> *bold*, # Title -> *Title*, [label](url) -> label (url)) with
  plain rules: no LLM call, same output for the same input.
- split_whatsapp_text: splits a text into parts of at most 4096 characters on
  paragraph, line or word boundaries. The connector does it for you when a
  reply is too long.
- BaseMessageEnhancer: write your own stage. It receives the OutgoingMessage
  built so far and returns the one to send.
- MessageEnhancerPipeline: runs enhancers in order, each one receiving the
  previous one's message. MessageGateway(message_enhancer=...) also takes a
  plain list, and wraps it in a pipeline.
- typing_refresh_interval: while a slow reply is produced, the connector sends
  the typing indicator again so it does not disappear.

The LLM is a LangChain fake chat model that returns a canned reply, so the
example runs without any API key.

Requires:
- httpx, installed with the dev dependencies: `poetry install --with dev`
  (or `pip install httpx`).

Run from the repository root:
    poetry run python examples/04_connectors/05_whatsapp_formatting_offline.py
"""
import asyncio
import logging
import sys
import warnings

from langchain_core.language_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from loguru import logger as log

from cel import MacawAssistant, MessageGateway, OutgoingMessage, OutgoingTextMessage, PromptTemplate, StreamMode
from cel.connectors import WhatsappConnector
from cel.message_enhancers import (
    BaseMessageEnhancer,
    MessageEnhancerPipeline,
    WhatsAppMarkdownEnhancer,
    format_whatsapp_markdown,
    split_whatsapp_text,
)
from cel.testing import DEFAULT_PHONE_NUMBER_ID, FakeGraphAPI, WebhookDriver

log.remove()
log.add(sys.stderr, level="ERROR")
# Cel.ai uploads a LangSmith trace of every LLM turn. Without LANGSMITH_API_KEY
# the upload fails; keep that out of this offline run.
logging.getLogger("langsmith").setLevel(logging.CRITICAL)
warnings.filterwarnings("ignore", module="langsmith")

# Placeholders: the fake accepts any token, and the driver signs with this secret.
APP_SECRET = "test-app-secret"
ACCESS_TOKEN = "test-access-token"
SLOW_WORK_SECONDS = 1.0

CLAUSE = ("This placeholder clause makes the reply long enough to go over the "
          "4096-character limit of a single WhatsApp text message.")
REPLY = (
    "# Your plan options\n\n"
    "* **Basic**: 5 USD a month\n"
    "* **Pro**: ~~15 USD~~ 12 USD a month this week\n\n"
    "All the details are on [our pricing page](https://example.com/pricing).\n\n"
    "## Terms\n\n"
    + "\n\n".join(f"{n}. {CLAUSE}" for n in range(1, 41))
)


def scripted_llm(**settings):
    # MacawAssistant builds its chat model with llm(**settings) on every turn.
    return GenericFakeChatModel(messages=iter([AIMessage(content=REPLY)]))


assistant = MacawAssistant(prompt=PromptTemplate("You are a sales assistant."), llm=scripted_llm)


@assistant.event("message")
async def on_message():
    # Stands in for slow work before the reply, such as a CRM lookup. Returning
    # nothing lets the LLM answer afterwards.
    await asyncio.sleep(SLOW_WORK_SECONDS)


class ReplyFooter(BaseMessageEnhancer):
    """Appends a footer to complete replies. Streamed parts are left alone."""

    def __init__(self, footer: str):
        self.footer = footer

    async def enhance(self, message: OutgoingMessage, is_partial: bool = False) -> OutgoingMessage:
        if not is_partial and isinstance(message, OutgoingTextMessage):
            message.content = f"{message.content}\n\n{self.footer}"
        return message


def build_gateway(graph_base_url: str) -> MessageGateway:
    whatsapp = WhatsappConnector(
        token=ACCESS_TOKEN,
        phone_number_id=DEFAULT_PHONE_NUMBER_ID,
        app_secret=APP_SECRET,
        stream_mode=StreamMode.FULL,
        base_url=graph_base_url,
        enable_typing_indicator=True,
        # Production keeps the default (20 seconds). Shorter here, so the
        # one-second "slow work" above shows a few refreshes.
        typing_refresh_interval=0.3,
    )
    # Order matters: format the LLM's Markdown first, then run stages that
    # write WhatsApp syntax themselves, like this footer.
    enhancers = MessageEnhancerPipeline([
        WhatsAppMarkdownEnhancer(),
        ReplyFooter("_Reply *PLANS* to compare them again_"),
    ])
    gateway = MessageGateway(assistant=assistant, message_enhancer=enhancers)
    gateway.register_connector(whatsapp)
    return gateway


def preview(text: str) -> str:
    return text.replace("\n", " | ")


async def main():
    sample = REPLY.split("## Terms")[0].strip()
    print("1. format_whatsapp_markdown")
    print(f"   Markdown: {preview(sample)}")
    print(f"   WhatsApp: {preview(format_whatsapp_markdown(sample))}")

    parts = split_whatsapp_text(REPLY)
    print(f"\n2. split_whatsapp_text: {len(REPLY)} characters -> {[len(part) for part in parts]}")

    print("\n3. The same reply through the gateway")
    with FakeGraphAPI() as graph:
        gateway = build_gateway(graph.base_url)
        print(f"   Enhancers: {gateway.message_enhancer!r}")

        async with WebhookDriver(gateway.app, APP_SECRET) as driver:
            result = await driver.send_text("Which plans do you have?")
            print(f"   Signed webhook -> HTTP {result.status_code}")

        # Wait until the last part, the one with the footer, was sent.
        await graph.async_wait_for(lambda calls: any("*PLANS*" in (call.text or "") for call in calls), timeout=15)

        typing = [call for call in graph.read_receipts if call.payload.get("typing_indicator")]
        texts = graph.texts()
        print(f"   Typing indicators sent: {len(typing)}")
        print(f"   Text messages sent: {len(texts)}, of {[len(text) for text in texts]} characters")
        print(f"   Start of the first one: {preview(texts[0][:90])}...")
        print(f"   End of the last one:    ...{preview(texts[-1][-60:])}")


if __name__ == "__main__":
    asyncio.run(main())
