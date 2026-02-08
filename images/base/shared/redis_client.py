"""Redis client wrapper for agent communication."""

from __future__ import annotations

import logging
import os
import time
from typing import Callable

import redis

from .models import (
    EventMessage,
    EventType,
    ResultMessage,
    TaskMessage,
    WorkerStatus,
)

logger = logging.getLogger(__name__)


class RedisClient:
    """Wrapper around Redis for structured agent messaging."""

    TASK_QUEUE_PREFIX = "tasks:"
    RESULT_KEY_PREFIX = "results:"
    EVENT_CHANNEL = "events:all"
    STATUS_PREFIX = "status:"
    HEARTBEAT_TTL = 90  # seconds

    def __init__(
        self,
        host: str | None = None,
        port: int | None = None,
        db: int = 0,
    ) -> None:
        self._host = host or os.environ.get("REDIS_HOST", "localhost")
        self._port = port or int(os.environ.get("REDIS_PORT", "6379"))
        self._db = db
        self._conn: redis.Redis | None = None

    @property
    def conn(self) -> redis.Redis:
        if self._conn is None:
            self._conn = redis.Redis(
                host=self._host,
                port=self._port,
                db=self._db,
                decode_responses=True,
                socket_connect_timeout=5,
                retry_on_timeout=True,
            )
        return self._conn

    def ping(self) -> bool:
        try:
            return self.conn.ping()
        except redis.ConnectionError:
            return False

    def wait_for_connection(self, max_retries: int = 30, base_delay: float = 1.0) -> None:
        for attempt in range(max_retries):
            if self.ping():
                logger.info("Connected to Redis at %s:%s", self._host, self._port)
                return
            delay = min(base_delay * (2 ** attempt), 30)
            logger.warning(
                "Redis not available (attempt %d/%d), retrying in %.1fs...",
                attempt + 1, max_retries, delay,
            )
            time.sleep(delay)
        raise ConnectionError(f"Failed to connect to Redis after {max_retries} attempts")

    # --- Task Queue ---

    def push_task(self, worker_id: str, task: TaskMessage) -> None:
        key = f"{self.TASK_QUEUE_PREFIX}{worker_id}"
        self.conn.rpush(key, task.to_json())
        logger.info("Pushed task %s to %s", task.task_id, worker_id)

    def pop_task(self, worker_id: str, timeout: int = 5) -> TaskMessage | None:
        key = f"{self.TASK_QUEUE_PREFIX}{worker_id}"
        result = self.conn.blpop(key, timeout=timeout)
        if result is None:
            return None
        _, raw = result
        return TaskMessage.from_json(raw)

    def peek_tasks(self, worker_id: str) -> list[TaskMessage]:
        key = f"{self.TASK_QUEUE_PREFIX}{worker_id}"
        items = self.conn.lrange(key, 0, -1)
        return [TaskMessage.from_json(raw) for raw in items]

    def task_queue_length(self, worker_id: str) -> int:
        key = f"{self.TASK_QUEUE_PREFIX}{worker_id}"
        return self.conn.llen(key)

    # --- Results ---

    def push_result(self, task_id: str, result: ResultMessage) -> None:
        key = f"{self.RESULT_KEY_PREFIX}{task_id}"
        self.conn.set(key, result.to_json())
        self.conn.expire(key, 86400)  # 24h TTL
        logger.info("Pushed result for task %s (status=%s)", task_id, result.status.value)

    def get_result(self, task_id: str) -> ResultMessage | None:
        key = f"{self.RESULT_KEY_PREFIX}{task_id}"
        raw = self.conn.get(key)
        if raw is None:
            return None
        return ResultMessage.from_json(raw)

    def wait_for_result(self, task_id: str, timeout: int = 600, poll_interval: float = 2.0) -> ResultMessage | None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            result = self.get_result(task_id)
            if result is not None:
                return result
            time.sleep(poll_interval)
        return None

    # --- Events (Pub/Sub for Discord) ---

    def publish_event(self, event: EventMessage) -> None:
        self.conn.publish(self.EVENT_CHANNEL, event.to_json())

    def subscribe_events(self, callback: Callable[[EventMessage], None]) -> None:
        pubsub = self.conn.pubsub()
        pubsub.subscribe(self.EVENT_CHANNEL)
        logger.info("Subscribed to %s", self.EVENT_CHANNEL)
        for message in pubsub.listen():
            if message["type"] != "message":
                continue
            try:
                event = EventMessage.from_json(message["data"])
                callback(event)
            except Exception:
                logger.exception("Error handling event")

    # --- Worker Status / Heartbeat ---

    def update_status(self, status: WorkerStatus) -> None:
        key = f"{self.STATUS_PREFIX}{status.worker_id}"
        self.conn.set(key, status.to_json())
        self.conn.expire(key, self.HEARTBEAT_TTL)

    def get_worker_status(self, worker_id: str) -> WorkerStatus | None:
        key = f"{self.STATUS_PREFIX}{worker_id}"
        raw = self.conn.get(key)
        if raw is None:
            return None
        return WorkerStatus.from_json(raw)

    def get_all_worker_ids(self) -> list[str]:
        keys = self.conn.keys(f"{self.STATUS_PREFIX}*")
        return [k.replace(self.STATUS_PREFIX, "") for k in keys]

    def get_all_workers(self) -> list[WorkerStatus]:
        worker_ids = self.get_all_worker_ids()
        workers = []
        for wid in worker_ids:
            ws = self.get_worker_status(wid)
            if ws is not None:
                workers.append(ws)
        return workers

    # --- Utility ---

    def clear_worker_queue(self, worker_id: str) -> int:
        key = f"{self.TASK_QUEUE_PREFIX}{worker_id}"
        length = self.conn.llen(key)
        self.conn.delete(key)
        return length

    def set_system_flag(self, flag: str, value: str, ttl: int | None = None) -> None:
        key = f"system:{flag}"
        self.conn.set(key, value)
        if ttl:
            self.conn.expire(key, ttl)

    def get_system_flag(self, flag: str) -> str | None:
        return self.conn.get(f"system:{flag}")

    def is_paused(self) -> bool:
        return self.get_system_flag("paused") == "1"

    def set_paused(self, paused: bool) -> None:
        self.set_system_flag("paused", "1" if paused else "0")
        event_type = EventType.SYSTEM_PAUSED if paused else EventType.SYSTEM_RESUMED
        msg = "System paused" if paused else "System resumed"
        self.publish_event(EventMessage(event_type=event_type, message=msg))
