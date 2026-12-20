# Running several pods

A Cel.ai gateway can run as several workers or pods behind a load balancer when
no request depends on state kept in one process. Share a Redis between the pods
and configure the components below. Every secret that ends up in a URL or a
token must be the same on every pod.

## Session lock

Messages of one conversation must not be processed at the same time by two
pods. Use `RedisSessionLockProvider`; see [Session Lock](./session_lock.md).

## Telegram

`TelegramConnector` no longer keeps per-user queues in memory. The order of the
messages of a chat comes from the gateway session lock, so every pod serializes
the same chat. If the gateway has no session lock, the connector serializes each
chat only inside its own process.

Each pod registers the Telegram webhook at startup, so pass the same
`security_token` to every pod:

```python
connector = TelegramConnector(
    token=os.environ["TELEGRAM_TOKEN"],
    security_token=os.environ["TELEGRAM_WEBHOOK_SECRET"],
)
```

## HTTP callbacks

`HttpCallbackProvider` stores callbacks in Redis when it gets a Redis client
(sync `redis.Redis` or async `redis.asyncio.Redis`), so a link created by one pod
can be opened on any other one.

- Keys are `<key_prefix>[:<namespace>]:callback:<id>` (default prefix
  `cel:callbacks`) and expire with the link TTL.
- Redis stores the handler *name*, never a function. Register the handlers by
  name on every pod, at import time.
- A single-use callback is claimed with `GETDEL` (a Lua script on Redis older
  than 6.2), so it runs once even if two pods receive it at the same time.
- `secret_key` and `encryption_key` must be shared: the defaults are random per
  process.

```python
from redis import asyncio as aioredis
from cel.gateway.http_callbacks import HttpCallbackProvider

callbacks = HttpCallbackProvider(
    redis=aioredis.from_url(os.environ["REDIS_URL"]),
    secret_key=os.environ["CALLBACK_SECRET_KEY"],
    encryption_key=os.environ["CALLBACK_ENCRYPTION_KEY"],  # at most 32 bytes
    namespace="tenant-a",
)

@callbacks.handler("payment_done")
async def payment_done(lead, params):
    ...

# in an event handler
url = await callbacks.acreate_callback(ctx.lead, "payment_done", ttl=600)
```

With an async client use `acreate_callback`, `aremove_callback` and
`aremove_callback_by_id`. Without Redis, callbacks stay in process memory and any
callable, closures included, can be used as before.

## Chatwoot (deprecated)

`ChatwootMiddleware` is out of the active roadmap and scheduled for removal; it
emits a `DeprecationWarning`. For existing deployments:

- Pass the same `security_token` to every pod. The token is checked in constant
  time. Without it a random token is generated per process.
- Pass `redis` (an async client) so that agent assignments are shared: the pod
  that receives the Chatwoot assignment webhook is usually not the one that
  receives the next user message. Assignments are stored under
  `cel:chatwoot:assignment[:<namespace>]:conversation:<id>` and
  `...:contact:<session id>` for 7 days by default (`assignment_ttl_seconds`).

## MessageGateway singleton

`MessageGateway.instance()` and `MessageGateway._instance` are deprecated and will
be removed in 0.9.0. They still return the last gateway created, with a
`DeprecationWarning`. Keep a reference to your gateway instead; connectors expose
it as `connector.gateway`.
