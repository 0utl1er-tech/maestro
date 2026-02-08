"""Base agent class with common lifecycle management."""

from __future__ import annotations

import logging
import os
import signal
import sys
import threading
import time
from abc import ABC, abstractmethod

from .models import EventMessage, EventType, WorkerStatus, _now_iso
from .redis_client import RedisClient

logger = logging.getLogger(__name__)


class BaseAgent(ABC):
    """Base class for all agents (Manager, Coder, Reviewer, Docs)."""

    def __init__(self, agent_id: str | None = None) -> None:
        self.agent_id = agent_id or os.environ.get("WORKER_ID", "unknown")
        self.redis = RedisClient()
        self._running = False
        self._heartbeat_thread: threading.Thread | None = None
        self._heartbeat_interval = 30

        signal.signal(signal.SIGTERM, self._handle_signal)
        signal.signal(signal.SIGINT, self._handle_signal)

    def _handle_signal(self, signum: int, frame) -> None:
        logger.info("Received signal %d, shutting down...", signum)
        self.stop()

    def _setup_logging(self) -> None:
        logging.basicConfig(
            level=logging.INFO,
            format=f"%(asctime)s [{self.agent_id}] %(levelname)s %(name)s: %(message)s",
            handlers=[logging.StreamHandler(sys.stdout)],
        )

    def _heartbeat_loop(self) -> None:
        while self._running:
            try:
                status = WorkerStatus(
                    worker_id=self.agent_id,
                    status="running",
                    last_heartbeat=_now_iso(),
                )
                self.redis.update_status(status)
            except Exception:
                logger.exception("Heartbeat failed")
            time.sleep(self._heartbeat_interval)

    def _start_heartbeat(self) -> None:
        self._heartbeat_thread = threading.Thread(
            target=self._heartbeat_loop, daemon=True
        )
        self._heartbeat_thread.start()

    def publish_event(self, event_type: EventType, message: str, **kwargs) -> None:
        event = EventMessage(
            event_type=event_type,
            message=message,
            worker_id=self.agent_id,
            **kwargs,
        )
        try:
            self.redis.publish_event(event)
        except Exception:
            logger.exception("Failed to publish event")

    @abstractmethod
    def run(self) -> None:
        """Main agent loop. Subclasses must implement."""

    def start(self) -> None:
        self._setup_logging()
        logger.info("Starting agent: %s", self.agent_id)

        self.redis.wait_for_connection()
        self._running = True
        self._start_heartbeat()

        self.publish_event(
            EventType.WORKER_ONLINE,
            f"Agent {self.agent_id} online",
        )

        try:
            self.run()
        except Exception:
            logger.exception("Agent crashed")
            self.publish_event(
                EventType.SYSTEM_ERROR,
                f"Agent {self.agent_id} crashed",
            )
            raise
        finally:
            self.stop()

    def stop(self) -> None:
        if not self._running:
            return
        self._running = False
        logger.info("Stopping agent: %s", self.agent_id)
        self.publish_event(
            EventType.WORKER_OFFLINE,
            f"Agent {self.agent_id} offline",
        )
