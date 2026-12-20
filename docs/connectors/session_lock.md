# Session Lock

Users often send several messages in a row. Without coordination, each message
starts its own assistant turn, and the turns of one conversation run at the same
time: they read the same history and state, burn LLM tokens in parallel, and can
reply out of order.

A session lock makes `MessageGateway.process_message()` handle the messages of a
session one at a time. The lock is acquired before the incoming middlewares and
held through the assistant turn and the delivery of the response. A message that
waits for its turn does not run middlewares or call the LLM.

Messages of different sessions keep running concurrently.

## Single worker

`InMemorySessionLockProvider` keeps one `asyncio.Lock` per session in the
process. It only coordinates messages handled by the same worker.

```python
from cel.gateway.message_gateway import MessageGateway
from cel.gateway.session_lock import InMemorySessionLockProvider

gateway = MessageGateway(
    assistant=ast,
    session_lock=InMemorySessionLockProvider(acquire_timeout_s=120),
)
```

## Multiple workers or pods

`RedisSessionLockProvider` stores the lock in Redis, so every worker and pod
sharing that Redis serializes the same session.

```python
from redis import asyncio as aioredis
from cel.gateway.session_lock import RedisSessionLockProvider

gateway = MessageGateway(
    assistant=ast,
    session_lock=RedisSessionLockProvider(
        redis=aioredis.from_url("redis://localhost:6379/0"),
        key_prefix="cel:session_lock:",
        ttl_ms=30_000,
        acquire_timeout_s=120,
    ),
)
```

- The lock is taken with `SET key token NX PX ttl_ms` and a random owner token.
- While a turn runs, the lock TTL is renewed every `ttl_ms / 3`, so long
  assistant or tool turns keep it. If a worker dies, the lock expires after
  `ttl_ms`.
- The lock is released by a Lua script that checks the owner token, so a worker
  can never release a lock that another worker holds.

If the lock is not acquired within `acquire_timeout_s`, the gateway logs an
error and drops the message.

## Lock scope

By default the lock key is `lead.get_session_id()`. To scope locks per partner
in multi-tenant deployments, set `include_partner_id=True`: the key becomes
`<partner_id>:<session_id>` when the lead has a `partner_id` attribute or a
`metadata["partner_id"]` value.

For any other scope, pass `session_lock_key_fn`:

```python
gateway = MessageGateway(
    assistant=ast,
    session_lock=provider,
    session_lock_key_fn=lambda lead: f"{lead.metadata['tenant']}:{lead.get_session_id()}",
)
```

Locks are not reentrant: code running inside a turn must not call
`process_message()` for the same session, or it waits until the lock times out.

## Custom backends

Subclass `BaseSessionLockProvider` and implement `acquire(lock_key)`, returning a
`SessionLockHandle`, and `release(handle)`. Raise `SessionLockTimeoutError` when
the lock cannot be acquired in time.
