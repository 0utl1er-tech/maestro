"""Docs agent entry point."""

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

from .doc_generator import DocGenerator

logger = logging.getLogger(__name__)


class DocsAgent(BaseAgent):
    """Worker agent that generates documentation."""

    def __init__(self) -> None:
        super().__init__(agent_id="docs")
        self.generator = DocGenerator()

    def run(self) -> None:
        logger.info("Docs agent ready. Waiting for documentation tasks...")

        while self._running:
            if self.redis.is_paused():
                time.sleep(2)
                continue

            task = self.redis.pop_task(self.agent_id, timeout=5)
            if task is None:
                continue

            self._update_status("writing", task.task_id)
            self.publish_event(
                EventType.TASK_STARTED,
                f"Docs generation started: {task.content[:60]}",
                task_id=task.task_id,
            )

            try:
                files = task.context.related_files
                generated_files = []

                content_lower = task.content.lower()
                if "readme" in content_lower:
                    path = self.generator.generate_readme(files, task.content)
                    generated_files.append(path)
                elif "api" in content_lower:
                    path = self.generator.generate_api_docs(files)
                    generated_files.append(path)
                else:
                    # Default: generate module docs + README
                    generated_files.extend(self.generator.generate_module_docs(files))
                    path = self.generator.generate_readme(files, task.content)
                    generated_files.append(path)

                result = ResultMessage(
                    task_id=task.task_id,
                    worker_id=self.agent_id,
                    status=TaskStatus.COMPLETED,
                    output=TaskOutput(
                        files_created=generated_files,
                        summary=f"Generated {len(generated_files)} documentation file(s).",
                    ),
                )
                self.redis.push_result(task.task_id, result)

                self.publish_event(
                    EventType.TASK_COMPLETED,
                    f"Docs generated: {len(generated_files)} file(s)",
                    task_id=task.task_id,
                )

            except Exception as exc:
                logger.exception("Documentation generation failed: %s", task.task_id)
                error_result = ResultMessage(
                    task_id=task.task_id,
                    worker_id=self.agent_id,
                    status=TaskStatus.FAILED,
                    error=str(exc),
                )
                self.redis.push_result(task.task_id, error_result)
                self.publish_event(
                    EventType.TASK_FAILED,
                    f"Docs failed: {str(exc)[:60]}",
                    task_id=task.task_id,
                )

            finally:
                self._update_status("idle")

    def _update_status(self, status: str, task_id: str | None = None) -> None:
        ws = WorkerStatus(
            worker_id=self.agent_id,
            status=status,
            current_task=task_id,
            last_heartbeat=_now_iso(),
        )
        self.redis.update_status(ws)


def main() -> None:
    agent = DocsAgent()
    agent.start()


if __name__ == "__main__":
    main()
