import json

from cel import FunctionContext, MacawAssistant, PromptTemplate
from cel.stores import BaseChatStateProvider, BaseHistoryProvider


def build_balance_agent(history_store: BaseHistoryProvider, state_store: BaseChatStateProvider) -> MacawAssistant:
    prompt = PromptTemplate(
        """You are the account assistant of Cel Bank, talking to {customer_name}.
Answer questions about their accounts. Use the get_balances tool for balances,
never guess them. Keep answers short.""",
        initial_state={"customer_name": "the customer"},
    )
    agent = MacawAssistant(
        name="Balance Agent",
        description="Answers questions about the accounts of registered customers",
        prompt=prompt,
        history_store=history_store,
        state_store=state_store,
    )

    @agent.function("get_balances", "Get the balance of every account of the customer", params=[])
    async def get_balances():
        # Demo data. A real agent would call your core banking API here.
        balances = {"checking": "1,250.00 USD", "savings": "8,400.00 USD"}
        return FunctionContext.response_text(json.dumps(balances))

    return agent
