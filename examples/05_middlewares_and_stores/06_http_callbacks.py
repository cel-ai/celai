"""
Level 5 · HTTP callbacks: continue the chat from a web page
==========================================================

Send the user a link. When the link is opened (a payment page, a login, a form
that posts back), your handler runs with the conversation it belongs to, and
can write to the user in the chat.

What you learn:
- HttpCallbackProvider: signed and encrypted links bound to a conversation.
  Single use and with an expiry by default.
- on_startup: hook the provider into the gateway's web server.
- Creating a link from a tool, and messaging the user from the handler through
  lead.connector.

Callbacks live in this process's memory. To serve them from several replicas,
pass a Redis client, register handlers by name, and share secret_key and
encryption_key (see the HttpCallbackProvider docstring).

Requires:
- OPENAI_API_KEY

Run from the repository root:
    poetry run python examples/05_middlewares_and_stores/06_http_callbacks.py

Say "I want to pay my 25 dollar bill", open the link you get in a browser, and
watch the confirmation arrive in the terminal.
"""
import sys

from dotenv import load_dotenv
from loguru import logger as log

from cel.assistants.common import Param
from cel.assistants.function_context import FunctionContext
from cel.assistants.macaw.macaw_assistant import MacawAssistant
from cel.connectors.cli.cli_connector import CliConnector
from cel.gateway.http_callbacks import HttpCallbackProvider
from cel.gateway.message_gateway import MessageGateway, StreamMode
from cel.gateway.model.conversation_lead import ConversationLead
from cel.gateway.model.message_gateway_context import MessageGatewayContext
from cel.prompt.prompt_template import PromptTemplate

load_dotenv()

# Keep errors only, so the chat stays readable. Cel.ai reports assistants
# without a "message" event handler as an error; this one has none on purpose.
log.remove()
log.add(sys.stderr, level="ERROR", filter=lambda record: record["message"] != "Event message not found")

LINK_TTL_SECONDS = 10 * 60

callbacks = HttpCallbackProvider(endpoint="pay")

prompt = PromptTemplate(
    "You are Celia, a billing assistant. When the customer wants to pay, create a "
    "payment link with the create_payment_link tool. Never write links yourself."
)
assistant = MacawAssistant(prompt=prompt)


async def on_payment_completed(lead: ConversationLead, params: dict):
    # The lead is restored from the link, with its connector attached, so the
    # handler can reach the right chat. params holds the query string.
    await lead.connector.send_text_message(lead, "Payment received. Thank you!")
    return {"message": "Payment confirmed. You can go back to the chat."}


@assistant.function("create_payment_link", "Create a payment link for the customer", params=[
    Param("amount", "number", "Amount to pay, in US dollars", required=True),
])
async def create_payment_link(params: dict, ctx: FunctionContext):
    url = await callbacks.acreate_callback(ctx.lead, on_payment_completed, ttl=LINK_TTL_SECONDS)
    # Send the link directly: an LLM retyping a long URL can corrupt it.
    await ctx.send_text_message(f"Pay ${params['amount']:.2f} here: {url}", append_to_history=False)
    return FunctionContext.response_text("The payment link was sent to the customer. It expires in 10 minutes.")


def on_startup(context: MessageGatewayContext):
    # Registers the GET /pay/{token} route. Links start with the gateway's
    # webhook_url, http://127.0.0.1:5004 here.
    callbacks.setup(context)


gateway = MessageGateway(assistant=assistant, host="127.0.0.1", port=5004, on_startup=on_startup)
gateway.register_connector(CliConnector(stream_mode=StreamMode.FULL))

if __name__ == "__main__":
    gateway.run()
