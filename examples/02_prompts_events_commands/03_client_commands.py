"""
Level 2 · Client commands
=========================

Slash commands typed by the user ("/help", "/roll 20") run your code and never
reach the LLM. Useful for operators, debugging and deterministic shortcuts.

What you learn:
- @assistant.client_command("name"): a handler for "/name arg1 arg2 ...".
- The commands MacawAssistant already provides: /reset, /reset all, /state and
  /history. Your own command with the same name replaces the built-in one.
- Commands are open to anyone by default. Level 5 (01_session_middleware.py)
  restricts them to logged-in operators.

Requires:
- OPENAI_API_KEY

Run from the repository root:
    poetry run python examples/02_prompts_events_commands/03_client_commands.py

Chat a bit, then try: /help, /roll, /roll 20, /history, /reset.
"""
import random
import sys

from dotenv import load_dotenv
from loguru import logger as log

from cel.assistants.macaw.macaw_assistant import MacawAssistant
from cel.assistants.request_context import RequestContext
from cel.connectors.cli.cli_connector import CliConnector
from cel.gateway.message_gateway import MessageGateway, StreamMode
from cel.prompt.prompt_template import PromptTemplate

load_dotenv()

# Keep errors only, so the chat stays readable. Cel.ai reports assistants
# without a "message" event handler as an error; this one has none on purpose.
log.remove()
log.add(sys.stderr, level="ERROR", filter=lambda record: record["message"] != "Event message not found")

prompt = PromptTemplate("You are Celia, a friendly assistant. Keep answers short and to the point.")
assistant = MacawAssistant(prompt=prompt)


# Command handlers receive their arguments by name: session, ctx, lead, connector,
# command and args (the words after the command).
@assistant.client_command("help")
async def help_command(ctx: RequestContext):
    await ctx.send_text_message(
        "Commands:\n"
        "/roll [sides]  roll a die (6 sides by default)\n"
        "/history       show the conversation history\n"
        "/state         show the conversation state\n"
        "/reset         forget the conversation history (/reset all also clears the state)",
        append_to_history=False,
    )


@assistant.client_command("roll")
async def roll_command(ctx: RequestContext, args: list[str]):
    sides = int(args[0]) if args and args[0].isdigit() else 6
    await ctx.send_text_message(f"You rolled a {random.randint(1, sides)} (d{sides})", append_to_history=False)


gateway = MessageGateway(assistant=assistant, host="127.0.0.1", port=5004)
gateway.register_connector(CliConnector(stream_mode=StreamMode.FULL))

if __name__ == "__main__":
    gateway.run()
