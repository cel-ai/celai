from cel.assistants.state_manager import AsyncStateManager


class TaskManager:
    """A to-do list stored in the conversation state, under the "tasks" key.

    Keeping the state logic in its own class keeps the tool handlers short and
    lets you test it without an LLM.
    """

    def __init__(self, state_manager: AsyncStateManager):
        self.state_manager = state_manager

    async def add(self, task: str) -> list[str]:
        async with self.state_manager as state:
            tasks = state.get("tasks", [])
            tasks.append(task)
            state["tasks"] = tasks
            return tasks

    async def list(self) -> list[str]:
        async with self.state_manager as state:
            return state.get("tasks", [])

    async def complete(self, task: str) -> bool:
        """Removes the task. Returns False when there is no such task."""
        async with self.state_manager as state:
            tasks = state.get("tasks", [])
            if task not in tasks:
                return False
            tasks.remove(task)
            state["tasks"] = tasks
            return True
