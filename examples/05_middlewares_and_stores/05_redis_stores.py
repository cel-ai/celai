"""
Level 5 · Production storage with Redis
=======================================

By default history and state live in process memory: they are lost on restart,
and each replica has its own copy. Store them in Redis instead, and serialize
the messages of each conversation with a distributed lock.

What you learn:
- RedisHistoryProviderAsync + ListRedisStoreAsync: conversation history.
- RedisChatStateProvider: conversation state.
- RedisSessionLockProvider: one message at a time per conversation, across
  every replica. A user who sends three quick messages gets three ordered
  answers instead of three racing ones.
- TTLs: history and state expire after 30 days without writes by default.
- Sharing one Redis client between all of them.

Requires:
- OPENAI_API_KEY
- TELEGRAM_TOKEN
- WEBHOOK_URL, or NGROK_AUTHTOKEN plus `pip install ngrok`.
- Redis. Set REDIS_URL if it is not on redis://localhost:6379/0.

Run from the repository root:
    poetry run python examples/05_middlewares_and_stores/05_redis_stores.py

Tell the bot your name, stop the script with Ctrl+C, start it again and ask
"what's my name?". Inspect the data with `redis-cli keys '*'`.
"""
import os

from dotenv import load_dotenv
from redis import asyncio as aioredis

from cel.assistants.macaw.macaw_assistant import MacawAssistant
from cel.connectors.telegram.telegram_connector import TelegramConnector
from cel.gateway.message_gateway import MessageGateway, StreamMode
from cel.gateway.session_lock import RedisSessionLockProvider
from cel.prompt.prompt_template import PromptTemplate
from cel.stores.common.list_redis_store_async import ListRedisStoreAsync
from cel.stores.history.history_redis_provider_async import RedisHistoryProviderAsync
from cel.stores.state.state_redis_provider import RedisChatStateProvider

load_dotenv()

redis = aioredis.Redis.from_url(os.getenv("REDIS_URL", "redis://localhost:6379/0"))

THIRTY_DAYS = 30 * 24 * 60 * 60

# Key prefixes keep each kind of data apart, e.g. "h:<session id>" for history.
history_store = RedisHistoryProviderAsync(ListRedisStoreAsync(redis), key_prefix="h", ttl=THIRTY_DAYS)
state_store = RedisChatStateProvider(redis, key_prefix="s", default_ttl=THIRTY_DAYS)

prompt = PromptTemplate("You are Celia, a friendly assistant with a good memory. Keep answers short.")
assistant = MacawAssistant(prompt=prompt, history_store=history_store, state_store=state_store)

webhook_url = os.getenv("WEBHOOK_URL")

gateway = MessageGateway(
    assistant=assistant,
    webhook_url=webhook_url,
    host="127.0.0.1",
    port=5004,
    # The lock expires on its own if a replica dies while holding it.
    session_lock=RedisSessionLockProvider(redis=redis),
)
gateway.register_connector(TelegramConnector(token=os.environ["TELEGRAM_TOKEN"], stream_mode=StreamMode.SENTENCE))

if __name__ == "__main__":
    gateway.run(enable_ngrok=not webhook_url)
