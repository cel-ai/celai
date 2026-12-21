"""
Level 4 · WhatsApp offline: no phone, no Meta account, no LLM
=============================================================

Run the real WhatsApp connector and gateway against an in-process fake of the
Meta Graph API. Signed webhooks go in, the replies are recorded by the fake.
Use this to develop and test WhatsApp flows on your laptop or in CI.

What you learn:
- cel.testing.FakeGraphAPI: stands in for graph.facebook.com. Pass its base_url
  to WhatsappConnector.
- cel.testing.WebhookDriver: builds and signs Meta webhooks, and posts them to
  the gateway's FastAPI app without opening a port.
- What the connector does with retries (deduplication) and forged signatures.

The assistant answers from a "message" event and never calls the LLM, so the
example runs without any API key.

Requires:
- httpx, installed with the dev dependencies: `poetry install --with dev`
  (or `pip install httpx`).

Run from the repository root:
    poetry run python examples/04_connectors/03_whatsapp_offline.py
"""
import asyncio
import sys

from loguru import logger as log

from cel.assistants.macaw.macaw_assistant import MacawAssistant
from cel.assistants.request_context import RequestContext
from cel.connectors.whatsapp.deduplication import InMemoryDeduplicator
from cel.connectors.whatsapp.whatsapp_connector import WhatsappConnector
from cel.gateway.message_gateway import MessageGateway, StreamMode
from cel.prompt.prompt_template import PromptTemplate
from cel.testing.driver import SignatureMode, WebhookDriver
from cel.testing.envelope import DEFAULT_PHONE_NUMBER_ID
from cel.testing.fake_graph_api import FakeGraphAPI

log.remove()
log.add(sys.stderr, level="ERROR")

# Placeholders: the fake accepts any token, and the driver signs with this secret.
APP_SECRET = "test-app-secret"
ACCESS_TOKEN = "test-access-token"

assistant = MacawAssistant(prompt=PromptTemplate("You are a test assistant."))


@assistant.event("message")
async def on_message(ctx: RequestContext):
    if (ctx.message.text or "").strip().lower() == "menu":
        await ctx.connector.send_buttons_message(ctx.lead, "What do you need?", options=["Balance", "Support"])
    else:
        await ctx.send_text_message(f"You said: {ctx.message.text}")
    return ctx.cancel_ai_response()


def build_gateway(graph_base_url: str) -> MessageGateway:
    whatsapp = WhatsappConnector(
        token=ACCESS_TOKEN,
        phone_number_id=DEFAULT_PHONE_NUMBER_ID,
        verify_token="test-verify-token",
        app_secret=APP_SECRET,
        deduplicator=InMemoryDeduplicator(),
        stream_mode=StreamMode.FULL,
        # Sends every Graph API call to the fake instead of graph.facebook.com.
        base_url=graph_base_url,
    )
    gateway = MessageGateway(assistant=assistant)
    gateway.register_connector(whatsapp)
    return gateway


async def main():
    with FakeGraphAPI() as graph:
        gateway = build_gateway(graph.base_url)

        async with WebhookDriver(gateway.app, APP_SECRET) as driver:
            result = await driver.send_text("hello")
            print(f"1. Signed text message      -> HTTP {result.status_code}")

            result = await driver.send(driver.builder.text("menu"))
            print(f"2. 'menu'                   -> HTTP {result.status_code}")

            # Meta retries a webhook when it does not get a fast 200. Same wamid,
            # same body: the deduplicator makes sure it is answered once.
            retried = driver.builder.text("are you there?")
            results = await driver.send_duplicates(retried, copies=3)
            print(f"3. Same webhook 3 times     -> HTTP {[r.status_code for r in results]}")

            result = await driver.send_text("forged", signature=SignatureMode.WRONG_SECRET)
            print(f"4. Wrong signature          -> HTTP {result.status_code}")

            result = await driver.send_text("unsigned", signature=SignatureMode.MISSING)
            print(f"5. Missing signature        -> HTTP {result.status_code}")

        print("\nMessages the assistant sent through the fake Graph API:")
        for call in graph.sent_messages:
            if call.text is not None:
                print(f"- text: {call.text}")
            else:
                interactive = call.payload["interactive"]
                buttons = [button["reply"]["title"] for button in interactive["action"]["buttons"]]
                print(f"- buttons: {interactive['body']['text']} {buttons}")


if __name__ == "__main__":
    asyncio.run(main())
