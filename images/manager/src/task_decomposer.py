"""Task decomposition and dependency management."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from shared.models import (
    TaskContext,
    TaskMessage,
    TaskStatus,
    TaskType,
)

from .claude_client import ClaudeClient

logger = logging.getLogger(__name__)

TYPE_MAP = {
    "code": TaskType.CODE,
    "review": TaskType.REVIEW,
    "docs": TaskType.DOCS,
    "test": TaskType.TEST,
    "fix": TaskType.FIX,
}


@dataclass
class TaskPlan:
    """A plan consisting of multiple sub-tasks with dependencies."""

    parent_task_id: str
    summary: str
    subtasks: list[TaskMessage] = field(default_factory=list)
    _id_map: dict[int, str] = field(default_factory=dict)

    @property
    def ready_tasks(self) -> list[TaskMessage]:
        """Return tasks that have all dependencies satisfied."""
        completed_ids = {
            t.task_id for t in self.subtasks if t.status == TaskStatus.COMPLETED
        }
        return [
            t
            for t in self.subtasks
            if t.status == TaskStatus.PENDING
            and all(dep in completed_ids for dep in t.context.depends_on)
        ]

    @property
    def is_complete(self) -> bool:
        return all(
            t.status in (TaskStatus.COMPLETED, TaskStatus.CANCELLED)
            for t in self.subtasks
        )

    @property
    def has_failures(self) -> bool:
        return any(t.status == TaskStatus.FAILED for t in self.subtasks)

    def mark_completed(self, task_id: str) -> None:
        for t in self.subtasks:
            if t.task_id == task_id:
                t.status = TaskStatus.COMPLETED
                return

    def mark_failed(self, task_id: str) -> None:
        for t in self.subtasks:
            if t.task_id == task_id:
                t.status = TaskStatus.FAILED
                return

    def mark_in_progress(self, task_id: str) -> None:
        for t in self.subtasks:
            if t.task_id == task_id:
                t.status = TaskStatus.IN_PROGRESS
                return


class TaskDecomposer:
    """Decomposes high-level tasks into executable sub-tasks."""

    def __init__(self, claude_client: ClaudeClient) -> None:
        self.claude = claude_client

    def decompose(self, task: TaskMessage) -> TaskPlan:
        """Decompose a task into a plan with sub-tasks."""
        context_str = ""
        if task.context.related_files:
            context_str += f"Related files: {', '.join(task.context.related_files)}\n"
        if task.context.requirements:
            context_str += f"Requirements: {', '.join(task.context.requirements)}\n"

        result = self.claude.decompose_task(task.content, context=context_str)

        plan = TaskPlan(
            parent_task_id=task.task_id,
            summary=result.get("summary", ""),
        )

        raw_subtasks = result.get("subtasks", [])

        # First pass: create tasks and build index-to-id mapping
        for idx, st in enumerate(raw_subtasks):
            task_msg = TaskMessage(
                content=st["content"],
                task_type=TYPE_MAP.get(st.get("type", "code"), TaskType.CODE),
                parent_task_id=task.task_id,
                priority=st.get("priority", 1),
                context=TaskContext(
                    related_files=st.get("related_files", []),
                    requirements=st.get("requirements", []),
                    depends_on=[],
                ),
                assigned_by="manager",
                assigned_to=st.get("assigned_to"),
            )
            plan.subtasks.append(task_msg)
            plan._id_map[idx] = task_msg.task_id

        # Second pass: resolve dependencies (index-based → task_id-based)
        for idx, st in enumerate(raw_subtasks):
            deps = st.get("dependencies", [])
            resolved = []
            for dep in deps:
                if isinstance(dep, int) and dep in plan._id_map:
                    resolved.append(plan._id_map[dep])
                elif isinstance(dep, str):
                    resolved.append(dep)
            plan.subtasks[idx].context.depends_on = resolved

        logger.info(
            "Decomposed task %s into %d subtasks: %s",
            task.task_id,
            len(plan.subtasks),
            plan.summary,
        )
        return plan
