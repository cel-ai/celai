"""
Level 4 · WhatsApp (Meta Cloud API), configured securely
========================================================

An assistant on WhatsApp with the settings a production webhook needs, plus
WhatsApp interactive messages: reply buttons, lists and link buttons.

What you learn:
- app_secret: every webhook must carry a valid X-Hub-Signature-256 header.
  Requests without one get 401, requests with a wrong one get 403.
- verify_token: answers Meta's subscription handshake.
- ssl=True: verifies the TLS certificate of the Graph API.
- InMemoryDeduplicator: Meta retries webhooks; each message is answered once.
  Use RedisDeduplicator when you run more than one replica.
- enable_typing_indicator and typing_refresh_interval: the user sees
  "typing..." while the assistant works, even on replies that take longer
  than the ~25 seconds after which WhatsApp hides the indicator.
- WhatsAppMarkdownEnhancer: rewrites the LLM's Markdown (**bold**, # Title,
  [label](url)) into WhatsApp formatting, without an LLM call. Replies longer
  than WhatsApp's 4096-character limit are split into several messages.
- send_buttons_message (up to 3 buttons), send_select_message (a list) and
  send_link_message. The option the user picks arrives as a text message.

GET /health on the gateway lists security warnings, e.g. a missing app_secret.

Requires:
- OPENAI_API_KEY
- WHATSAPP_TOKEN: access token of your Meta app (WhatsApp > API Setup).
- WHATSAPP_PHONE_NUMBER_ID: id of the sender phone number (same page).
- WHATSAPP_APP_SECRET: App settings > Basic > App secret.
- WHATSAPP_VERIFY_TOKEN: any string you choose. Type the same value in Meta's
  webhook configuration.
- A public HTTPS URL for port 5004: set WEBHOOK_URL if you run your own tunnel,
  or set NGROK_AUTHTOKEN and `pip install ngrok`. Register <public URL>/whatsapp/
  (with the trailing slash) as the callback URL in Meta, subscribed to "messages".

Run from the repository root:
    poetry run python examples/04_connectors/02_whatsapp_assistant.py

On WhatsApp, send "buttons", "list", "link", or chat normally.
"""
import os

from dotenv import load_dotenv

from cel import MacawAssistant, MessageGateway, PromptTemplate, RequestContext, StreamMode
from cel.connectors import WhatsappConnector
from cel.connectors.whatsapp import InMemoryDeduplicator
from cel.message_enhancers import WhatsAppMarkdownEnhancer

load_dotenv()

prompt = PromptTemplate("You are Celia, a friendly assistant on WhatsApp. Keep answers short.")
assistant = MacawAssistant(prompt=prompt)


@assistant.event("message")
async def on_message(ctx: RequestContext):
    text = (ctx.message.text or "").strip().lower()
    whatsapp = ctx.connector

    if text == "buttons":
        await whatsapp.send_buttons_message(
            ctx.lead, "How was your experience?", options=["Great", "Okay", "Bad"], footer="Tap one option"
        )
        return ctx.cancel_ai_response()

    if text == "list":
        # Lists hold up to 10 rows. button_text opens the list.
        await whatsapp.send_select_message(
            ctx.lead, "Pick a topic", options=["Pricing", "Opening hours", "Delivery", "Talk to a human"],
            button_text="See topics",
        )
        return ctx.cancel_ai_response()

    if text == "link":
        await whatsapp.send_link_message(
            ctx.lead, "Everything about Cel.ai", links=[{"text": "Open GitHub", "url": "https://github.com/cel-ai/celai"}]
        )
        return ctx.cancel_ai_response()


whatsapp = WhatsappConnector(
    token=os.environ["WHATSAPP_TOKEN"],
    phone_number_id=os.environ["WHATSAPP_PHONE_NUMBER_ID"],
    verify_token=os.environ["WHATSAPP_VERIFY_TOKEN"],
    app_secret=os.environ["WHATSAPP_APP_SECRET"],
    ssl=True,
    deduplicator=InMemoryDeduplicator(),
    # WhatsApp has no message editing, so each sentence goes out as soon as it
    # is ready instead of waiting for the full reply.
    stream_mode=StreamMode.SENTENCE,
    # Marks each incoming message as read and shows "typing..." until the reply
    # is sent. WhatsApp hides the indicator after ~25 seconds, so it is sent
    # again every typing_refresh_interval seconds. These are the defaults.
    enable_typing_indicator=True,
    typing_refresh_interval=20.0,
)

webhook_url = os.getenv("WEBHOOK_URL")

gateway = MessageGateway(
    assistant=assistant,
    webhook_url=webhook_url,
    host="127.0.0.1",
    port=5004,
    # Pauses between sentences, longer for longer sentences, so the reply reads
    # like someone typing. Applies to StreamMode.SENTENCE.
    delivery_rate_control=True,
    # Deterministic and offline, so it also works on streamed sentences.
    message_enhancer=WhatsAppMarkdownEnhancer(),
)
gateway.register_connector(whatsapp)

if __name__ == "__main__":
    gateway.run(enable_ngrok=not webhook_url)
