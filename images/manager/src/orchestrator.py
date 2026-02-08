"""Manager orchestrator: coordinates task execution across workers."""

from __future__ import annotations

import logging
import time

from shared.models import (
    EventMessage,
    EventType,
    ResultMessage,
    TaskContext,
    TaskMessage,
    TaskStatus,
    TaskType,
)
from shared.redis_client import RedisClient

from .claude_client import ClaudeClient
from .task_decomposer import TaskDecomposer, TaskPlan

logger = logging.getLogger(__name__)


class Orchestrator:
    """Manages task lifecycle: decompose → assign → monitor → finalize."""

    def __init__(self, redis: RedisClient, claude: ClaudeClient) -> None:
        self.redis = redis
        self.claude = claude
        self.decomposer = TaskDecomposer(claude)
        self.active_plans: dict[str, TaskPlan] = {}
        self.task_results: dict[str, ResultMessage] = {}
        self.max_retries = 3
        self.retry_counts: dict[str, int] = {}

    def submit_task(self, task: TaskMessage) -> TaskPlan:
        """Decompose and begin executing a task."""
        self.redis.publish_event(
            EventMessage(
                event_type=EventType.TASK_CREATED,
                message=f"New task received: {task.content[:80]}",
                task_id=task.task_id,
                worker_id="manager",
            )
        )

        plan = self.decomposer.decompose(task)
        self.active_plans[task.task_id] = plan

        # Handle decomposition failure (0 subtasks)
        if not plan.subtasks:
            logger.error("Task %s decomposed into 0 subtasks", task.task_id)
            self.redis.publish_event(
                EventMessage(
                    event_type=EventType.TASK_FAILED,
                    message=f"Failed to decompose task: {plan.summary or 'unknown error'}",
                    task_id=task.task_id,
                    worker_id="manager",
                    details=f"Original instruction: {task.content[:500]}",
                )
            )
            return plan

        self.redis.publish_event(
            EventMessage(
                event_type=EventType.TASK_CREATED,
                message=f"Task decomposed into {len(plan.subtasks)} subtasks: {plan.summary}",
                task_id=task.task_id,
                worker_id="manager",
                details="\n".join(
                    f"  - {st.task_id} ({st.task_type.value}) → {st.assigned_to}: {st.content[:60]}"
                    for st in plan.subtasks
                ),
            )
        )

        self._dispatch_ready(plan)
        return plan

    def _dispatch_ready(self, plan: TaskPlan) -> None:
        """Send all dependency-satisfied tasks to their assigned workers."""
        for task in plan.ready_tasks:
            if task.assigned_to is None:
                task.assigned_to = self._select_worker(task)
            plan.mark_in_progress(task.task_id)
            self.redis.push_task(task.assigned_to, task)

            # Emit on subtask ID (for detailed tracking)
            self.redis.publish_event(
                EventMessage(
                    event_type=EventType.TASK_ASSIGNED,
                    message=f"Task assigned: {task.content[:60]}",
                    task_id=task.task_id,
                    worker_id=task.assigned_to,
                )
            )
            # Also emit on parent task ID (so Discord bot can reply to original message)
            self.redis.publish_event(
                EventMessage(
                    event_type=EventType.TASK_ASSIGNED,
                    message=f"Subtask dispatched to `{task.assigned_to}`: {task.content[:80]}",
                    task_id=plan.parent_task_id,
                    worker_id=task.assigned_to,
                )
            )
            logger.info("Dispatched %s to %s", task.task_id, task.assigned_to)

    def _select_worker(self, task: TaskMessage) -> str:
        """Select the best worker for a task based on type and load."""
        if task.task_type == TaskType.REVIEW:
            return "reviewer"
        if task.task_type == TaskType.DOCS:
            return "docs"

        # For code/test/fix tasks, pick the coder with the shortest queue
        coders = ["coder-1", "coder-2"]
        loads = {w: self.redis.task_queue_length(w) for w in coders}
        return min(loads, key=loads.get)

    def process_result(self, result: ResultMessage) -> None:
        """Handle a result from a worker."""
        self.task_results[result.task_id] = result

        # Find which plan this task belongs to
        plan: TaskPlan | None = None
        for p in self.active_plans.values():
            for st in p.subtasks:
                if st.task_id == result.task_id:
                    plan = p
                    break
            if plan:
                break

        if plan is None:
            logger.warning("Received result for unknown task %s", result.task_id)
            return

        if result.status == TaskStatus.COMPLETED:
            plan.mark_completed(result.task_id)
            logger.info("Task %s completed by %s", result.task_id, result.worker_id)

            # Notify progress on the parent task
            completed = sum(1 for t in plan.subtasks if t.status == TaskStatus.COMPLETED)
            total = len(plan.subtasks)
            self.redis.publish_event(
                EventMessage(
                    event_type=EventType.TASK_STARTED,
                    message=f"Subtask completed ({completed}/{total}): {result.output.summary[:100]}",
                    task_id=plan.parent_task_id,
                    worker_id=result.worker_id,
                )
            )

            # Evaluate the result
            evaluation = self.claude.evaluate_result(
                self._get_task_content(plan, result.task_id),
                result.output.summary,
            )

            if evaluation["next_action"] == "request_fix":
                self._request_fix(plan, result, evaluation)
            elif evaluation["next_action"] == "request_review":
                self._request_review(plan, result)
            elif evaluation["next_action"] == "request_docs":
                self._request_docs(plan, result)

            # Dispatch next batch of ready tasks
            self._dispatch_ready(plan)

            if plan.is_complete:
                self._finalize_plan(plan)

        elif result.status == TaskStatus.FAILED:
            self._handle_failure(plan, result)

    def _get_task_content(self, plan: TaskPlan, task_id: str) -> str:
        for st in plan.subtasks:
            if st.task_id == task_id:
                return st.content
        return ""

    def _request_fix(self, plan: TaskPlan, result: ResultMessage, evaluation: dict) -> None:
        """Create a fix task based on evaluation feedback."""
        fix_task = TaskMessage(
            content=evaluation.get("fix_instructions", evaluation["feedback"]),
            task_type=TaskType.FIX,
            parent_task_id=plan.parent_task_id,
            assigned_to=result.worker_id,
            context=TaskContext(
                related_files=result.output.files_created + result.output.files_modified,
            ),
        )
        plan.subtasks.append(fix_task)
        plan.mark_in_progress(fix_task.task_id)
        self.redis.push_task(fix_task.assigned_to, fix_task)
        logger.info("Requested fix from %s: %s", result.worker_id, fix_task.content[:60])

    def _request_review(self, plan: TaskPlan, result: ResultMessage) -> None:
        """Create a review task for completed code."""
        review_task = TaskMessage(
            content=f"Review the following files: {', '.join(result.output.files_created + result.output.files_modified)}",
            task_type=TaskType.REVIEW,
            parent_task_id=plan.parent_task_id,
            assigned_to="reviewer",
            context=TaskContext(
                related_files=result.output.files_created + result.output.files_modified,
            ),
        )
        plan.subtasks.append(review_task)
        self._dispatch_ready(plan)

    def _request_docs(self, plan: TaskPlan, result: ResultMessage) -> None:
        """Create a documentation task."""
        docs_task = TaskMessage(
            content=f"Generate documentation for: {', '.join(result.output.files_created + result.output.files_modified)}",
            task_type=TaskType.DOCS,
            parent_task_id=plan.parent_task_id,
            assigned_to="docs",
            context=TaskContext(
                related_files=result.output.files_created + result.output.files_modified,
            ),
        )
        plan.subtasks.append(docs_task)
        self._dispatch_ready(plan)

    def _handle_failure(self, plan: TaskPlan, result: ResultMessage) -> None:
        """Handle task failure with retry logic."""
        key = result.task_id
        self.retry_counts[key] = self.retry_counts.get(key, 0) + 1

        if self.retry_counts[key] < self.max_retries:
            logger.warning(
                "Task %s failed (attempt %d/%d), retrying...",
                result.task_id, self.retry_counts[key], self.max_retries,
            )
            # Notify progress on the parent task
            self.redis.publish_event(
                EventMessage(
                    event_type=EventType.TASK_STARTED,
                    message=f"Subtask failed, retrying (attempt {self.retry_counts[key]+1}/{self.max_retries}): {result.error or 'unknown error'}",
                    task_id=plan.parent_task_id,
                    worker_id="manager",
                )
            )
            # Re-queue the original task
            for st in plan.subtasks:
                if st.task_id == result.task_id:
                    st.status = TaskStatus.PENDING
                    self._dispatch_ready(plan)
                    break
        else:
            plan.mark_failed(result.task_id)
            logger.error("Task %s failed after %d retries", result.task_id, self.max_retries)
            # Notify on the subtask ID
            self.redis.publish_event(
                EventMessage(
                    event_type=EventType.TASK_FAILED,
                    message=f"Subtask failed after {self.max_retries} retries: {result.error}",
                    task_id=result.task_id,
                    worker_id=result.worker_id,
                )
            )

            # Check if the entire plan is now dead (all non-completed tasks failed)
            all_done_or_failed = all(
                st.status in (TaskStatus.COMPLETED, TaskStatus.FAILED)
                for st in plan.subtasks
            )
            has_any_success = any(
                st.status == TaskStatus.COMPLETED for st in plan.subtasks
            )

            if all_done_or_failed and not plan.is_complete:
                # Plan cannot proceed — report failure on the PARENT task ID
                failed_tasks = [
                    st for st in plan.subtasks if st.status == TaskStatus.FAILED
                ]
                details = "\n".join(
                    f"  - {st.task_id}: {st.content[:60]}"
                    for st in failed_tasks
                )
                self.redis.publish_event(
                    EventMessage(
                        event_type=EventType.TASK_FAILED,
                        message=f"Task failed: {len(failed_tasks)}/{len(plan.subtasks)} subtasks failed",
                        task_id=plan.parent_task_id,
                        worker_id="manager",
                        details=details,
                    )
                )
                logger.error(
                    "Plan %s failed: %d/%d subtasks failed",
                    plan.parent_task_id, len(failed_tasks), len(plan.subtasks),
                )

    def _finalize_plan(self, plan: TaskPlan) -> None:
        """Finalize a completed plan and report results."""
        tasks_and_results = []
        for st in plan.subtasks:
            res = self.task_results.get(st.task_id)
            tasks_and_results.append({
                "task": st.content,
                "result": res.output.summary if res else "N/A",
            })

        summary = self.claude.summarize_project(tasks_and_results)

        self.redis.publish_event(
            EventMessage(
                event_type=EventType.TASK_COMPLETED,
                message=f"Project completed: {plan.summary}",
                task_id=plan.parent_task_id,
                worker_id="manager",
                details=summary,
            )
        )

        logger.info("Plan %s completed. Summary: %s", plan.parent_task_id, summary[:200])

    def poll_results(self, timeout: float = 2.0) -> list[ResultMessage]:
        """Check for new results from all active tasks."""
        results = []
        for plan in self.active_plans.values():
            for st in plan.subtasks:
                if st.status == TaskStatus.IN_PROGRESS:
                    result = self.redis.get_result(st.task_id)
                    if result is not None and st.task_id not in self.task_results:
                        results.append(result)
        return results

    def get_status_summary(self) -> dict:
        """Return a summary of all active plans and tasks."""
        summary = {"plans": [], "workers": []}
        for plan_id, plan in self.active_plans.items():
            plan_info = {
                "plan_id": plan_id,
                "summary": plan.summary,
                "total": len(plan.subtasks),
                "completed": sum(1 for t in plan.subtasks if t.status == TaskStatus.COMPLETED),
                "in_progress": sum(1 for t in plan.subtasks if t.status == TaskStatus.IN_PROGRESS),
                "pending": sum(1 for t in plan.subtasks if t.status == TaskStatus.PENDING),
                "failed": sum(1 for t in plan.subtasks if t.status == TaskStatus.FAILED),
            }
            summary["plans"].append(plan_info)

        for ws in self.redis.get_all_workers():
            summary["workers"].append({
                "id": ws.worker_id,
                "status": ws.status,
                "current_task": ws.current_task,
            })

        return summary
