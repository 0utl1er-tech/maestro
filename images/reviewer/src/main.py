"""Reviewer agent entry point."""

from __future__ import annotations

import logging
import time

from shared.base_agent import BaseAgent
from shared.models import (
    EventType,
    ResultMessage,
    TaskOutput,
    TaskStatus,
    WorkerStatus,
    _now_iso,
)

from .reviewer import Reviewer

logger = logging.getLogger(__name__)


class ReviewerAgent(BaseAgent):
    """Worker agent that performs code reviews."""

    def __init__(self) -> None:
        super().__init__(agent_id="reviewer")
        self.reviewer = Reviewer()

    def run(self) -> None:
        logger.info("Reviewer agent ready. Waiting for review tasks...")

        while self._running:
            if self.redis.is_paused():
                time.sleep(2)
                continue

            task = self.redis.pop_task(self.agent_id, timeout=5)
            if task is None:
                continue

            self._update_status("reviewing", task.task_id)
            self.publish_event(
                EventType.TASK_STARTED,
                f"Review started: {task.content[:60]}",
                task_id=task.task_id,
            )

            try:
                files = task.context.related_files
                if not files:
                    # Try to extract file paths from task content
                    files = self._extract_paths(task.content)

                review_result = self.reviewer.review_files(files)
                formatted = self.reviewer.format_review(review_result)

                result = ResultMessage(
                    task_id=task.task_id,
                    worker_id=self.agent_id,
                    status=TaskStatus.COMPLETED,
                    output=TaskOutput(
                        summary=formatted,
                        details={
                            "approved": review_result.approved,
                            "score": review_result.score,
                            "issue_count": len(review_result.issues),
                        },
                    ),
                )
                self.redis.push_result(task.task_id, result)

                self.publish_event(
                    EventType.REVIEW_RESULT,
                    f"Review complete (score: {review_result.score}/10)",
                    task_id=task.task_id,
                    details=formatted,
                )

            except Exception as exc:
                logger.exception("Review failed: %s", task.task_id)
                error_result = ResultMessage(
                    task_id=task.task_id,
                    worker_id=self.agent_id,
                    status=TaskStatus.FAILED,
                    error=str(exc),
                )
                self.redis.push_result(task.task_id, error_result)
                self.publish_event(
                    EventType.TASK_FAILED,
                    f"Review failed: {str(exc)[:60]}",
                    task_id=task.task_id,
                )

            finally:
                self._update_status("idle")

    def _extract_paths(self, content: str) -> list[str]:
        """Extract file paths from task content."""
        import re
        return re.findall(r"/shared/\S+\.py", content)

    def _update_status(self, status: str, task_id: str | None = None) -> None:
        ws = WorkerStatus(
            worker_id=self.agent_id,
            status=status,
            current_task=task_id,
            last_heartbeat=_now_iso(),
        )
        self.redis.update_status(ws)


def main() -> None:
    agent = ReviewerAgent()
    agent.start()


if __name__ == "__main__":
    main()
