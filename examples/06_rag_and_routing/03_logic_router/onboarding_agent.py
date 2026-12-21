from cel import FunctionContext, MacawAssistant, Param, PromptTemplate
from cel.stores import BaseChatStateProvider, BaseHistoryProvider


def build_onboarding_agent(history_store: BaseHistoryProvider, state_store: BaseChatStateProvider) -> MacawAssistant:
    prompt = PromptTemplate(
        """You are the onboarding assistant of Cel Bank.
The customer has no account yet. Ask for their full name and email address, one
at a time. When you have both, call the register_customer tool.
Do not answer other questions until the customer is registered."""
    )
    agent = MacawAssistant(
        name="Onboarding Agent",
        description="Registers new customers",
        prompt=prompt,
        history_store=history_store,
        state_store=state_store,
    )

    @agent.function("register_customer", "Register the customer once you have their name and email", params=[
        Param("full_name", "string", "Customer's full name", required=True),
        Param("email", "string", "Customer's email address", required=True),
    ])
    async def register_customer(params: dict, ctx: FunctionContext):
        # The router reads "is_registered" to send the next messages to the
        # balance agent.
        async with ctx.state_manager() as state:
            state["customer_name"] = params["full_name"]
            state["email"] = params["email"]
            state["is_registered"] = True
        return FunctionContext.response_text(
            "Customer registered. Welcome them and tell them they can now ask about their balance."
        )

    return agent
