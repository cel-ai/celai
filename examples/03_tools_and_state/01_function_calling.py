"""
Level 3 · Tools (function calling)
==================================

Give the assistant a Python function it can call. The LLM decides when to call
it and with which arguments, then uses the result to write its answer.

What you learn:
- @assistant.function(name, description, params): declare a tool.
- Param: name, type, description, required and enum for each argument.
- FunctionContext.response_text: hand the result back to the LLM.
- Keep tools async: the gateway serves every conversation on one event loop.

Requires:
- OPENAI_API_KEY
- Internet access to the public Coinbase price API (no key needed).

Run from the repository root:
    poetry run python examples/03_tools_and_state/01_function_calling.py

Ask: "How much is bitcoin?", "And ETH in euros?".
"""
import sys

import aiohttp
from dotenv import load_dotenv
from loguru import logger as log

from cel.assistants.common import Param
from cel.assistants.function_context import FunctionContext
from cel.assistants.macaw.macaw_assistant import MacawAssistant
from cel.connectors.cli.cli_connector import CliConnector
from cel.gateway.message_gateway import MessageGateway, StreamMode
from cel.prompt.prompt_template import PromptTemplate

load_dotenv()

# Keep errors only, so the chat stays readable. Cel.ai reports assistants
# without a "message" event handler as an error; this one has none on purpose.
log.remove()
log.add(sys.stderr, level="ERROR", filter=lambda record: record["message"] != "Event message not found")

prompt = PromptTemplate(
    "You are CryptoBot. You answer questions about cryptocurrency prices. "
    "Always use the get_crypto_price tool for prices, never guess them."
)
assistant = MacawAssistant(prompt=prompt)


async def fetch_spot_price(asset: str, currency: str) -> float:
    url = f"https://api.coinbase.com/v2/prices/{asset}-{currency}/spot"
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
        async with session.get(url) as response:
            response.raise_for_status()
            data = await response.json()
            return float(data["data"]["amount"])


# The name and the descriptions are what the LLM reads to decide when and how to
# call the tool: make them precise.
@assistant.function("get_crypto_price", "Get the current spot price of a cryptocurrency", params=[
    Param("asset", "string", "Ticker symbol of the cryptocurrency, e.g. BTC, ETH, SOL", required=True),
    Param("currency", "string", "Currency of the price, USD by default", required=False, enum=["USD", "EUR"]),
])
async def get_crypto_price(params: dict):
    asset = params["asset"].upper()
    currency = params.get("currency", "USD")
    try:
        price = await fetch_spot_price(asset, currency)
    except Exception as e:
        log.error(f"Price lookup failed for {asset}: {e}")
        # Tell the LLM what happened, so it can explain it to the user.
        return FunctionContext.response_text(f"The price of {asset} is not available right now.")

    return FunctionContext.response_text(f"{asset} spot price: {price:,.2f} {currency}")


gateway = MessageGateway(assistant=assistant, host="127.0.0.1", port=5004)
gateway.register_connector(CliConnector(stream_mode=StreamMode.FULL))

if __name__ == "__main__":
    gateway.run()
