"""
Pluggable durable queue dispatcher for WhatsApp connector.

Provides interfaces and implementations for dispatching webhook processing
tasks, from simple FastAPI BackgroundTasks to durable Redis Streams.
"""
from __future__ import annotations

import abc
import asyncio
import json
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Awaitable, Callable

from loguru import logger as log

if TYPE_CHECKING:
    from fastapi import BackgroundTasks
    from redis.asyncio import Redis


@dataclass
class TaskPayload:
    """Payload for a dispatched task."""
    task_id: str
    data: dict
    metadata: dict | None = None


class TaskDispatcher(abc.ABC):
    """Abstract interface for task dispatching.

    Implementations handle how webhook processing tasks are queued and executed.
    """

    @abc.abstractmethod
    async def dispatch(
        self,
        handler: Callable[[dict], Awaitable[None]],
        data: dict,
        metadata: dict | None = None,
    ) -> None:
        """Dispatch a task for processing.

        Args:
            handler: Async function to process the data.
            data: The webhook payload to process.
            metadata: Optional metadata about the task.
        """
        raise NotImplementedError

    async def start(self) -> None:
        """Start the dispatcher (e.g., consumer loops). No-op by default."""
        pass

    async def stop(self) -> None:
        """Stop the dispatcher and clean up resources. No-op by default."""
        pass


class BackgroundTasksDispatcher(TaskDispatcher):
    """Dispatcher that wraps FastAPI BackgroundTasks.

    This is the default dispatcher for backward compatibility with existing
    deployments. Tasks run in-process and are not durable across restarts.

    Usage:
        In a route handler, create with the injected BackgroundTasks:

        @router.post("/")
        async def hook(background_tasks: BackgroundTasks):
            dispatcher = BackgroundTasksDispatcher(background_tasks)
            await dispatcher.dispatch(process_message, data)
    """

    def __init__(self, background_tasks: "BackgroundTasks"):
        self.background_tasks = background_tasks

    async def dispatch(
        self,
        handler: Callable[[dict], Awaitable[None]],
        data: dict,
        metadata: dict | None = None,
    ) -> None:
        self.background_tasks.add_task(handler, data)


class RedisStreamDispatcher(TaskDispatcher):
    """Durable dispatcher using Redis Streams.

    Provides at-least-once delivery with consumer groups. Messages survive
    pod restarts and crashed workers can be recovered via XAUTOCLAIM.

    Args:
        redis: An async Redis client (redis.asyncio.Redis).
        stream_key: The Redis stream key. Defaults to "cel:whatsapp:tasks".
        consumer_group: Consumer group name. Defaults to "cel-workers".
        consumer_name: This consumer's name. Defaults to a unique ID.
        maxlen: Approximate max stream length (MAXLEN ~). Defaults to 100000.
        block_ms: Block time for XREADGROUP. Defaults to 5000ms.
        claim_min_idle_ms: Minimum idle time for XAUTOCLAIM. Defaults to 60000ms.
        batch_size: Number of messages to read per XREADGROUP. Defaults to 10.
    """

    def __init__(
        self,
        redis: "Redis",
        stream_key: str = "cel:whatsapp:tasks",
        consumer_group: str = "cel-workers",
        consumer_name: str | None = None,
        maxlen: int = 100000,
        block_ms: int = 5000,
        claim_min_idle_ms: int = 60000,
        batch_size: int = 10,
    ):
        self.redis = redis
        self.stream_key = stream_key
        self.consumer_group = consumer_group
        self.consumer_name = consumer_name or f"worker-{uuid.uuid4().hex[:8]}"
        self.maxlen = maxlen
        self.block_ms = block_ms
        self.claim_min_idle_ms = claim_min_idle_ms
        self.batch_size = batch_size

        self._handler: Callable[[dict], Awaitable[None]] | None = None
        self._running = False
        self._consumer_task: asyncio.Task | None = None

    def set_handler(self, handler: Callable[[dict], Awaitable[None]]) -> None:
        """Set the handler for processing messages from the stream.

        Must be called before start() if using as a consumer.
        """
        self._handler = handler

    async def dispatch(
        self,
        handler: Callable[[dict], Awaitable[None]],
        data: dict,
        metadata: dict | None = None,
    ) -> None:
        """Add a task to the Redis stream."""
        task_id = uuid.uuid4().hex
        payload = {
            "task_id": task_id,
            "data": json.dumps(data),
        }
        if metadata:
            payload["metadata"] = json.dumps(metadata)

        await self.redis.xadd(
            self.stream_key,
            payload,
            maxlen=self.maxlen,
            approximate=True,
        )
        log.debug(f"Dispatched task {task_id} to stream {self.stream_key}")

    async def start(self) -> None:
        """Start the consumer loop for processing stream messages."""
        if self._running:
            return

        await self._ensure_consumer_group()
        self._running = True
        self._consumer_task = asyncio.create_task(self._consumer_loop())
        log.info(
            f"Started Redis stream consumer {self.consumer_name} "
            f"on {self.stream_key}/{self.consumer_group}"
        )

    async def stop(self) -> None:
        """Stop the consumer loop gracefully."""
        if not self._running:
            return

        self._running = False
        if self._consumer_task:
            self._consumer_task.cancel()
            try:
                await self._consumer_task
            except asyncio.CancelledError:
                pass
            self._consumer_task = None
        log.info(f"Stopped Redis stream consumer {self.consumer_name}")

    async def _ensure_consumer_group(self) -> None:
        """Create the consumer group if it doesn't exist."""
        try:
            await self.redis.xgroup_create(
                self.stream_key,
                self.consumer_group,
                id="0",
                mkstream=True,
            )
            log.debug(f"Created consumer group {self.consumer_group}")
        except Exception as e:
            if "BUSYGROUP" in str(e):
                log.debug(f"Consumer group {self.consumer_group} already exists")
            else:
                raise

    async def _consumer_loop(self) -> None:
        """Main consumer loop processing new and pending messages."""
        while self._running:
            try:
                await self._claim_stalled_messages()
                await self._process_new_messages()
            except asyncio.CancelledError:
                break
            except Exception as e:
                log.error(f"Error in consumer loop: {e}")
                await asyncio.sleep(1)

    async def _claim_stalled_messages(self) -> None:
        """Recover messages from crashed consumers via XAUTOCLAIM."""
        try:
            result = await self.redis.xautoclaim(
                self.stream_key,
                self.consumer_group,
                self.consumer_name,
                min_idle_time=self.claim_min_idle_ms,
                start_id="0-0",
                count=self.batch_size,
            )
            if result and len(result) > 1:
                messages = result[1] if isinstance(result[1], list) else []
                for msg_id, fields in messages:
                    if fields:
                        await self._process_message(msg_id, fields)
        except Exception as e:
            if "NOGROUP" not in str(e):
                log.error(f"Error claiming stalled messages: {e}")

    async def _process_new_messages(self) -> None:
        """Read and process new messages from the stream."""
        try:
            result = await self.redis.xreadgroup(
                self.consumer_group,
                self.consumer_name,
                {self.stream_key: ">"},
                count=self.batch_size,
                block=self.block_ms,
            )
            if result:
                for stream_name, messages in result:
                    for msg_id, fields in messages:
                        await self._process_message(msg_id, fields)
        except Exception as e:
            if "NOGROUP" not in str(e):
                log.error(f"Error reading new messages: {e}")

    async def _process_message(
        self,
        msg_id: bytes | str,
        fields: dict[bytes | str, bytes | str],
    ) -> None:
        """Process a single message and ACK on success."""
        if not self._handler:
            log.warning("No handler set, skipping message")
            return

        try:
            data_raw = fields.get(b"data") or fields.get("data")
            if data_raw:
                if isinstance(data_raw, bytes):
                    data_raw = data_raw.decode("utf-8")
                data = json.loads(data_raw)
                await self._handler(data)

            msg_id_str = msg_id.decode("utf-8") if isinstance(msg_id, bytes) else msg_id
            await self.redis.xack(self.stream_key, self.consumer_group, msg_id_str)
            log.debug(f"Processed and ACKed message {msg_id_str}")
        except Exception as e:
            task_id = fields.get(b"task_id") or fields.get("task_id", "unknown")
            log.error(f"Error processing message {task_id}: {e}")
