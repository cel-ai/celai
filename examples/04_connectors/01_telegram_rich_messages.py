"""
Level 4 · Telegram: buttons, keyboards and smart messages
=========================================================

Beyond plain text: link buttons, option keyboards, and a message enhancer that
turns LLM replies into rich messages when they offer choices.

What you learn:
- ctx.send_link_message: a link as a button, on any connector.
- connector.send_select_message: a keyboard with options. The option the user
  taps arrives as a normal text message.
- SmartMessageEnhancerOpenAI: a small LLM call that turns a reply such as
  "Do you prefer A or B?" into an option keyboard.

Requires:
- OPENAI_API_KEY
- TELEGRAM_TOKEN: create a bot with @BotFather.
- WEBHOOK_URL: public HTTPS URL that reaches port 5004, e.g. from a tunnel.
  Or leave it empty, set NGROK_AUTHTOKEN and `pip install ngrok`: the example
  then opens an ngrok tunnel for you.

Run from the repository root:
    poetry run python examples/04_connectors/01_telegram_rich_messages.py

In Telegram, send "menu", "links", or ask "help me pick a pizza".
"""
import os

from dotenv import load_dotenv

from cel.assistants.macaw.macaw_assistant import MacawAssistant
from cel.assistants.request_context import RequestContext
from cel.connectors.telegram.telegram_connector import TelegramConnector
from cel.gateway.message_gateway import MessageGateway, StreamMode
from cel.message_enhancers.smart_message_enhancer_openai import SmartMessageEnhancerOpenAI
from cel.prompt.prompt_template import PromptTemplate

load_dotenv()

prompt = PromptTemplate(
    "You are Celia, the assistant of a pizza place. When you offer choices, "
    "list them clearly so the customer can pick one. Keep answers short."
)
assistant = MacawAssistant(prompt=prompt)


@assistant.event("message")
async def on_message(ctx: RequestContext):
    text = (ctx.message.text or "").strip().lower()

    if text == "links":
        await ctx.send_link_message("Learn more about Cel.ai", "Open GitHub", "https://github.com/cel-ai/celai")
        return ctx.cancel_ai_response()

    if text == "menu":
        # Any connector implements send_select_message. Telegram shows a keyboard
        # that hides itself after one tap.
        await ctx.connector.send_select_message(
            ctx.lead, "What would you like to order?", options=["Margherita", "Pepperoni", "Veggie"]
        )
        return ctx.cancel_ai_response()


webhook_url = os.getenv("WEBHOOK_URL")

gateway = MessageGateway(
    assistant=assistant,
    webhook_url=webhook_url,
    host="127.0.0.1",
    port=5004,
    # Runs on every outgoing message. With only_full_messages=True it looks at
    # complete replies only, so use it with StreamMode.FULL.
    message_enhancer=SmartMessageEnhancerOpenAI(model="gpt-4o-mini"),
)
gateway.register_connector(TelegramConnector(token=os.environ["TELEGRAM_TOKEN"], stream_mode=StreamMode.FULL))

if __name__ == "__main__":
    gateway.run(enable_ngrok=not webhook_url)
