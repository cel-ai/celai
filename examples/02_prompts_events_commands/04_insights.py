"""
Level 2 · Conversation insights
===============================

Insights extract structured facts from the conversation (name, city, budget...)
with a separate LLM call, and hand them to an "insights" event. Use them to
build a customer profile while the user chats normally.

What you learn:
- insight_targets: the facts to extract, each with a short description.
- @assistant.event("insights"): receives the extracted facts as `data`.
- assistant.do_insights(lead): run the extraction on demand.
- Saving the facts in the conversation state, where /state can show them.

On webhook connectors (Telegram, WhatsApp) the extraction also runs in the
background after every reply. In this terminal example you trigger it with
/insights.

Requires:
- OPENAI_API_KEY

Run from the repository root:
    poetry run python examples/02_prompts_events_commands/04_insights.py

Say something like "I'm Ana, I live in Lima and I'd like to travel to Japan in
April with my two kids", then type /insights and /state.
"""
import sys

from dotenv import load_dotenv
from loguru import logger as log

from cel.assistants.macaw.macaw_assistant import MacawAssistant
from cel.assistants.macaw.macaw_settings import MacawSettings
from cel.assistants.request_context import RequestContext
from cel.connectors.cli.cli_connector import CliConnector
from cel.gateway.message_gateway import MessageGateway, StreamMode
from cel.prompt.prompt_template import PromptTemplate

load_dotenv()

# Keep errors only, so the chat stays readable. Cel.ai reports assistants
# without a "message" event handler as an error; this one has none on purpose.
log.remove()
log.add(sys.stderr, level="ERROR", filter=lambda record: record["message"] != "Event message not found")

prompt = PromptTemplate("You are Celia, a travel assistant. Help the customer plan a trip. Keep answers short.")

insight_targets = {
    "name": "Customer's first name",
    "home_city": "City where the customer lives",
    "destination": "Where the customer wants to travel",
    "travel_dates": "When the customer wants to travel",
    "party_size": "How many people travel, including the customer",
}

assistant = MacawAssistant(
    prompt=prompt,
    insight_targets=insight_targets,
    # The extraction reads the last N messages of the conversation.
    settings=MacawSettings(insights_history_window_length=10),
)


@assistant.event("insights")
async def on_insights(ctx: RequestContext, data: dict):
    if not data:
        return
    # Merge the new facts into a "profile" kept in the conversation state.
    async with ctx.state_manager() as state:
        profile = state.get("profile", {})
        profile.update(data)
        state["profile"] = profile


@assistant.client_command("insights")
async def insights_command(ctx: RequestContext):
    insights = await assistant.do_insights(ctx.lead)
    await ctx.send_text_message(f"Insights: {insights or 'nothing yet'}", append_to_history=False)


gateway = MessageGateway(assistant=assistant, host="127.0.0.1", port=5004)
gateway.register_connector(CliConnector(stream_mode=StreamMode.FULL))

if __name__ == "__main__":
    gateway.run()
