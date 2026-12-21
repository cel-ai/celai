"""
Level 5 · Invite-only access
============================

Open your bot only to people you invite. InvitationGuardMiddleware rejects
everyone without a valid invitation code, and gives operators chat commands
and HTTP endpoints to create invitations.

What you learn:
- InvitationGuardMiddleware: invitation codes (#XXXXXX) stored in Redis,
  single use. A code in any message, or in a t.me/<bot>?start=... link, claims
  the invitation.
- The bootstrap code (backdoor_invite_code) lets the first operator in.
- Operator commands after /login <master key>: /invite <name> sends an
  invitation link and its QR code, plus /authinfo, /reset_auth and /help.
- gateway_api_key: protects the middleware's HTTP endpoints, e.g.
  POST /middlewares/InvitationGuardMiddleware/middleware/guard/invitations
  with the key in the "x-api-key" header.
- The invitation_accepted event, to greet new users by name.

Requires:
- OPENAI_API_KEY
- TELEGRAM_TOKEN and TELEGRAM_BOT_NAME (the bot username, without @).
- WEBHOOK_URL, or NGROK_AUTHTOKEN plus `pip install ngrok`.
- Redis. Set REDIS_URL if it is not on redis://localhost:6379/0.
- GUARD_MASTER_KEY: the operator password for /login.
- GUARD_BOOTSTRAP_CODE: a code for the first operator, "#" plus 6 letters or
  digits, e.g. #Ab12Cd. Keep it secret.
- GATEWAY_API_KEY: the key for the HTTP endpoints.

Run from the repository root:
    poetry run python examples/05_middlewares_and_stores/03_invitation_guard.py

In Telegram: send the bootstrap code, then /login <master key>, then
/invite Ana. Open the link from another Telegram account.
"""
import os

from dotenv import load_dotenv

from cel.assistants.macaw.macaw_assistant import MacawAssistant
from cel.assistants.request_context import RequestContext
from cel.connectors.telegram.telegram_connector import TelegramConnector
from cel.gateway.message_gateway import MessageGateway, StreamMode
from cel.middlewares.invitation_guard import InvitationEntry, InvitationGuardMiddleware
from cel.prompt.prompt_template import PromptTemplate

load_dotenv()

prompt = PromptTemplate("You are Celia, the assistant of a private beta. Keep answers short and friendly.")
assistant = MacawAssistant(prompt=prompt)

guard = InvitationGuardMiddleware(
    # Used to build the t.me links and QR codes that /invite sends.
    telegram_bot_name=os.environ["TELEGRAM_BOT_NAME"],
    redis=os.getenv("REDIS_URL", "redis://localhost:6379/0"),
    master_key=os.environ["GUARD_MASTER_KEY"],
    backdoor_invite_code=os.environ["GUARD_BOOTSTRAP_CODE"],
    reject_message="This assistant is invite-only. Ask the team for an invitation.",
)


@assistant.event(InvitationGuardMiddleware.events.invitation_accepted)
async def on_invitation_accepted(ctx: RequestContext, data: InvitationEntry | None):
    # data is None for the bootstrap code, which has no invitation behind it.
    name = data.name if data and data.name else "there"
    await ctx.send_text_message(f"Welcome to the beta, {name}!", append_to_history=False)


webhook_url = os.getenv("WEBHOOK_URL")

gateway = MessageGateway(
    assistant=assistant,
    webhook_url=webhook_url,
    host="127.0.0.1",
    port=5004,
    # Without a key, the gateway does not expose the middleware's HTTP endpoints.
    gateway_api_key=os.environ["GATEWAY_API_KEY"],
)
gateway.register_middleware(guard)
gateway.register_connector(TelegramConnector(token=os.environ["TELEGRAM_TOKEN"], stream_mode=StreamMode.SENTENCE))

if __name__ == "__main__":
    gateway.run(enable_ngrok=not webhook_url)
