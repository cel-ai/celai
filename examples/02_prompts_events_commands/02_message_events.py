"""
Level 2 · Message events
========================

Run your own code on every incoming message, before the LLM answers. Use it to
reply without the LLM, to send progress messages, or to stop the LLM reply.

What you learn:
- @assistant.event("message"): a handler called for every incoming message.
- ctx.send_text_message: reply directly, with or without adding to the history.
- ctx.blend_message: let the LLM rewrite a fixed text in the conversation's tone
  and language.
- ctx.cancel_ai_response(): stop here, the LLM does not answer this message.
- Returning None: the message continues to the LLM as usual.

Requires:
- OPENAI_API_KEY

Run from the repository root:
    poetry run python examples/02_prompts_events_commands/02_message_events.py

Try: "ping", "promo", "slow question: why is the sky blue?", or anything else.
"""
import asyncio
import sys

from dotenv import load_dotenv
from loguru import logger as log

from cel.assistants.macaw.macaw_assistant import MacawAssistant
from cel.assistants.request_context import RequestContext
from cel.connectors.cli.cli_connector import CliConnector
from cel.gateway.message_gateway import MessageGateway, StreamMode
from cel.prompt.prompt_template import PromptTemplate

load_dotenv()

log.remove()
log.add(sys.stderr, level="ERROR")

prompt = PromptTemplate("You are Celia, a friendly assistant. Keep answers short and to the point.")
assistant = MacawAssistant(prompt=prompt)


# Handlers receive their arguments by name. Ask for any of: session, ctx, lead,
# message, connector, data, state, history.
# An event name has a single handler: registering "message" twice keeps the last one.
@assistant.event("message")
async def on_message(session: str, ctx: RequestContext):
    text = (ctx.message.text or "").strip().lower()

    if text == "ping":
        # A direct reply, without the LLM. append_to_history=False keeps it out of
        # the conversation history, so the LLM never sees it.
        await ctx.send_text_message("pong", append_to_history=False)
        return ctx.cancel_ai_response()

    if text == "promo":
        # The fixed text is rewritten by the LLM to match the tone and language of
        # the conversation. It is added to the history, so the LLM can refer to it.
        blended = await ctx.blend_message("You have a 10% discount on your next order this week.")
        await ctx.send_text_message(blended)
        return ctx.cancel_ai_response()

    if text.startswith("slow"):
        # Progress messages for slow work. The typing action is ignored by
        # connectors that do not support it, like the CLI.
        await ctx.send_text_message("Let me think about that...", append_to_history=False)
        await ctx.send_typing_action()
        await asyncio.sleep(2)

    # None lets the message reach the LLM, which answers as usual.
    return None


gateway = MessageGateway(assistant=assistant, host="127.0.0.1", port=5004)
gateway.register_connector(CliConnector(stream_mode=StreamMode.FULL))

if __name__ == "__main__":
    gateway.run()
