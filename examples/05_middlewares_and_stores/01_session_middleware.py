"""
Level 5 · Middlewares: sessions and protected commands
======================================================

Middlewares run on every incoming message before the assistant, and can stop it.
SessionMiddleware tracks each conversation in Redis, fires lifecycle events, and
only lets logged-in operators use client commands.

What you learn:
- gateway.register_middleware: middlewares run in registration order.
- SessionMiddleware events: new_conversation, login, logout.
- /login <master key> and /logout. Other slash commands are ignored until the
  user logs in. /logout also forgets the session: the next message starts a
  new conversation.
- message.metadata["time_since_last_request"], added by the middleware.

Requires:
- OPENAI_API_KEY
- TELEGRAM_TOKEN
- WEBHOOK_URL, or NGROK_AUTHTOKEN plus `pip install ngrok`.
- Redis, e.g. `docker run -p 6379:6379 redis`. Set REDIS_URL if it is not on
  redis://localhost:6379/0.
- SESSION_MASTER_KEY: the password for /login. Use a long random string.

Run from the repository root:
    poetry run python examples/05_middlewares_and_stores/01_session_middleware.py

In Telegram, try /state (ignored), then /login <your key>, /state again, and
/logout.
"""
import os

from dotenv import load_dotenv

from cel.assistants.macaw.macaw_assistant import MacawAssistant
from cel.assistants.request_context import RequestContext
from cel.connectors.telegram.telegram_connector import TelegramConnector
from cel.gateway.message_gateway import MessageGateway, StreamMode
from cel.middlewares.session_middleware import SessionMiddleware
from cel.prompt.prompt_template import PromptTemplate

load_dotenv()

prompt = PromptTemplate("You are Celia, a friendly assistant. Keep answers short and to the point.")
assistant = MacawAssistant(prompt=prompt)

session = SessionMiddleware(
    redis=os.getenv("REDIS_URL", "redis://localhost:6379/0"),
    master_key=os.environ["SESSION_MASTER_KEY"],
)


@assistant.event(SessionMiddleware.events.new_conversation)
async def on_new_conversation(ctx: RequestContext):
    # The first message of a conversation still reaches the LLM after this event.
    await ctx.send_text_message("Welcome! This is your first message here.", append_to_history=False)


@assistant.event(SessionMiddleware.events.login)
async def on_login(ctx: RequestContext):
    await ctx.send_text_message("Operator mode on. Try /state or /history.", append_to_history=False)


@assistant.event("message")
async def on_message(ctx: RequestContext):
    elapsed = (ctx.message.metadata or {}).get("time_since_last_request")
    if elapsed and elapsed > 60 * 60:
        await ctx.send_text_message("Welcome back!", append_to_history=False)


webhook_url = os.getenv("WEBHOOK_URL")

gateway = MessageGateway(assistant=assistant, webhook_url=webhook_url, host="127.0.0.1", port=5004)
gateway.register_middleware(session)
gateway.register_connector(TelegramConnector(token=os.environ["TELEGRAM_TOKEN"], stream_mode=StreamMode.SENTENCE))

if __name__ == "__main__":
    gateway.run(enable_ngrok=not webhook_url)
