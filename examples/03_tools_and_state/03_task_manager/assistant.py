"""
Level 3 · Putting it together: a to-do assistant
================================================

Several tools that share the conversation state make a small application: the
LLM understands the request and the tools keep the data.

What you learn:
- Designing a set of tools that work together (add, list, complete).
- Moving state logic into a helper class (task_manager.py).
- Returning structured results to the LLM as JSON.

Requires:
- OPENAI_API_KEY

Run from the repository root:
    poetry run python examples/03_tools_and_state/03_task_manager/assistant.py

Try: "remind me to buy milk and to call mom", "what's on my list?",
"I bought the milk".
"""
import json
import sys
from datetime import datetime

from dotenv import load_dotenv
from loguru import logger as log

from cel.assistants.common import Param
from cel.assistants.function_context import FunctionContext
from cel.assistants.macaw.macaw_assistant import MacawAssistant
from cel.connectors.cli.cli_connector import CliConnector
from cel.gateway.message_gateway import MessageGateway, StreamMode
from cel.prompt.prompt_template import PromptTemplate

from task_manager import TaskManager

load_dotenv()

# Keep errors only, so the chat stays readable. Cel.ai reports assistants
# without a "message" event handler as an error; this one has none on purpose.
log.remove()
log.add(sys.stderr, level="ERROR", filter=lambda record: record["message"] != "Event message not found")

prompt = PromptTemplate(
    """You are Tasky, a to-do list assistant. Today is {today}.
Use the tools to add, list and complete tasks. Before completing a task, list the
tasks and use the exact task text. Keep answers short.""",
    initial_state={"today": lambda: datetime.now().strftime("%Y-%m-%d")},
)
assistant = MacawAssistant(prompt=prompt)


@assistant.function("add_task", "Add a task to the customer's to-do list", params=[
    Param("task", "string", "Short description of the task", required=True),
])
async def add_task(params: dict, ctx: FunctionContext):
    tasks = await TaskManager(ctx.state_manager()).add(params["task"])
    return FunctionContext.response_text(f"Task added. The list has {len(tasks)} tasks.")


@assistant.function("list_tasks", "List the pending tasks of the customer", params=[])
async def list_tasks(ctx: FunctionContext):
    tasks = await TaskManager(ctx.state_manager()).list()
    return FunctionContext.response_text(json.dumps({"pending_tasks": tasks}))


@assistant.function("complete_task", "Mark a task as done and remove it from the list", params=[
    Param("task", "string", "Exact text of the task, as returned by list_tasks", required=True),
])
async def complete_task(params: dict, ctx: FunctionContext):
    done = await TaskManager(ctx.state_manager()).complete(params["task"])
    if not done:
        return FunctionContext.response_text(f"There is no task called '{params['task']}'. List the tasks first.")
    return FunctionContext.response_text("Task completed.")


gateway = MessageGateway(assistant=assistant, host="127.0.0.1", port=5004)
gateway.register_connector(CliConnector(stream_mode=StreamMode.FULL))

if __name__ == "__main__":
    gateway.run()
