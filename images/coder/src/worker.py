"""Coder worker: listens for tasks, executes with Claude CLI, reports results."""

from __future__ import annotations

import logging
import time

from shared.base_agent import BaseAgent
from shared.models import (
    EventType,
    ResultMessage,
    TaskMessage,
    TaskOutput,
    TaskStatus,
    TaskType,
    WorkerStatus,
    _now_iso,
)

from .aider_wrapper import CoderCLI

logger = logging.getLogger(__name__)


class CoderWorker(BaseAgent):
    """Worker agent that executes coding tasks via Claude CLI."""

    def __init__(self) -> None:
        super().__init__()
        self.coder = CoderCLI()

    def run(self) -> None:
        logger.info("Coder worker %s ready. Waiting for tasks...", self.agent_id)

        while self._running:
            if self.redis.is_paused():
                time.sleep(2)
                continue

            task = self.redis.pop_task(self.agent_id, timeout=5)
            if task is None:
                continue

            self._update_status("busy", task.task_id)
            self.publish_event(
                EventType.TASK_STARTED,
                f"Started: {task.content[:60]}",
                task_id=task.task_id,
            )

            try:
                result = self._execute_task(task)
                self.redis.push_result(task.task_id, result)

                event_type = (
                    EventType.TASK_COMPLETED
                    if result.status == TaskStatus.COMPLETED
                    else EventType.TASK_FAILED
                )
                self.publish_event(
                    event_type,
                    f"{'Completed' if result.status == TaskStatus.COMPLETED else 'Failed'}: {task.content[:60]}",
                    task_id=task.task_id,
                    details=result.output.summary,
                )

            except Exception as exc:
                logger.exception("Task execution crashed: %s", task.task_id)
                error_result = ResultMessage(
                    task_id=task.task_id,
                    worker_id=self.agent_id,
                    status=TaskStatus.FAILED,
                    error=str(exc),
                )
                self.redis.push_result(task.task_id, error_result)
                self.publish_event(
                    EventType.TASK_FAILED,
                    f"Crashed: {task.content[:60]}",
                    task_id=task.task_id,
                    details=str(exc),
                )

            finally:
                self._update_status("idle")

    def _execute_task(self, task: TaskMessage) -> ResultMessage:
        if task.task_type in (TaskType.CODE, TaskType.FIX):
            return self._execute_code_task(task)
        elif task.task_type == TaskType.TEST:
            return self._execute_test_task(task)
        else:
            return self._execute_code_task(task)

    def _execute_code_task(self, task: TaskMessage) -> ResultMessage:
        coder_result = self.coder.execute(
            message=task.content,
            files=task.context.related_files or None,
            requirements=task.context.requirements or None,
        )

        if not coder_result.success:
            return ResultMessage(
                task_id=task.task_id,
                worker_id=self.agent_id,
                status=TaskStatus.FAILED,
                error=coder_result.stderr[:500],
                output=TaskOutput(summary=f"Claude CLI failed: {coder_result.stderr[:200]}"),
            )

        test_files = [f for f in coder_result.files_created if "test" in f.lower()]
        test_summary = ""
        if test_files:
            test_result = self.coder.run_tests()
            test_summary = f" Tests: {'PASS' if test_result.success else 'FAIL'}"
            if not test_result.success:
                test_summary += f" ({test_result.stderr[:100]})"

        summary = (
            f"Created {len(coder_result.files_created)} files, "
            f"modified {len(coder_result.files_modified)} files.{test_summary}"
        )

        return ResultMessage(
            task_id=task.task_id,
            worker_id=self.agent_id,
            status=TaskStatus.COMPLETED,
            output=TaskOutput(
                files_created=coder_result.files_created,
                files_modified=coder_result.files_modified,
                summary=summary,
            ),
        )

    def _execute_test_task(self, task: TaskMessage) -> ResultMessage:
        test_path = None
        if task.context.related_files:
            test_path = task.context.related_files[0]

        test_result = self.coder.run_tests(test_path)

        return ResultMessage(
            task_id=task.task_id,
            worker_id=self.agent_id,
            status=TaskStatus.COMPLETED if test_result.success else TaskStatus.FAILED,
            output=TaskOutput(
                summary=f"Tests {'passed' if test_result.success else 'failed'}: {test_result.stdout[:200]}",
            ),
            error=test_result.stderr[:500] if not test_result.success else None,
        )

    def _update_status(self, status: str, task_id: str | None = None) -> None:
        ws = WorkerStatus(
            worker_id=self.agent_id,
            status=status,
            current_task=task_id,
            last_heartbeat=_now_iso(),
        )
        self.redis.update_status(ws)
