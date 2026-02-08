"""Manager agent entry point."""

from __future__ import annotations

import logging
import time

from shared.base_agent import BaseAgent
from shared.models import EventType, TaskMessage

from .claude_client import ClaudeClient
from .orchestrator import Orchestrator

logger = logging.getLogger(__name__)


class ManagerAgent(BaseAgent):
    """Manager agent: receives tasks, decomposes, orchestrates workers."""

    def __init__(self) -> None:
        super().__init__(agent_id="manager")
        self.claude = ClaudeClient()
        self.orchestrator = Orchestrator(self.redis, self.claude)

    def run(self) -> None:
        """Main loop: listen for tasks on the manager queue and poll results."""
        logger.info("Manager agent ready. Waiting for tasks...")

        while self._running:
            if self.redis.is_paused():
                time.sleep(2)
                continue

            # Check for new top-level tasks
            task = self.redis.pop_task("manager", timeout=1)
            if task is not None:
                logger.info("Received new task: %s", task.task_id)
                try:
                    self.orchestrator.submit_task(task)
                except Exception:
                    logger.exception("Failed to submit task %s", task.task_id)
                    self.publish_event(
                        EventType.SYSTEM_ERROR,
                        f"Failed to decompose task: {task.task_id}",
                        task_id=task.task_id,
                    )

            # Poll for results from workers
            results = self.orchestrator.poll_results()
            for result in results:
                try:
                    self.orchestrator.process_result(result)
                except Exception:
                    logger.exception("Failed to process result for %s", result.task_id)

            time.sleep(0.5)


def main() -> None:
    agent = ManagerAgent()
    agent.start()


if __name__ == "__main__":
    main()
