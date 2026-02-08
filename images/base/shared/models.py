"""Message models for inter-agent communication."""

from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


class TaskType(str, Enum):
    CODE = "code"
    REVIEW = "review"
    DOCS = "docs"
    TEST = "test"
    FIX = "fix"


class TaskStatus(str, Enum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class EventType(str, Enum):
    TASK_CREATED = "task_created"
    TASK_ASSIGNED = "task_assigned"
    TASK_STARTED = "task_started"
    TASK_COMPLETED = "task_completed"
    TASK_FAILED = "task_failed"
    TASK_CANCELLED = "task_cancelled"
    WORKER_ONLINE = "worker_online"
    WORKER_OFFLINE = "worker_offline"
    REVIEW_RESULT = "review_result"
    SYSTEM_ERROR = "system_error"
    SYSTEM_PAUSED = "system_paused"
    SYSTEM_RESUMED = "system_resumed"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _gen_id() -> str:
    return uuid.uuid4().hex[:12]


@dataclass
class TaskContext:
    related_files: list[str] = field(default_factory=list)
    requirements: list[str] = field(default_factory=list)
    depends_on: list[str] = field(default_factory=list)


@dataclass
class TaskMessage:
    content: str
    task_type: TaskType = TaskType.CODE
    task_id: str = field(default_factory=lambda: f"task_{_gen_id()}")
    parent_task_id: str | None = None
    priority: int = 1
    context: TaskContext = field(default_factory=TaskContext)
    assigned_by: str = "manager"
    assigned_to: str | None = None
    created_at: str = field(default_factory=_now_iso)
    deadline: str | None = None
    status: TaskStatus = TaskStatus.PENDING

    def to_json(self) -> str:
        d = asdict(self)
        d["task_type"] = self.task_type.value
        d["status"] = self.status.value
        return json.dumps(d, ensure_ascii=False)

    @classmethod
    def from_json(cls, raw: str | bytes) -> TaskMessage:
        d = json.loads(raw)
        d["task_type"] = TaskType(d["task_type"])
        d["status"] = TaskStatus(d["status"])
        d["context"] = TaskContext(**d["context"])
        return cls(**d)


@dataclass
class TaskOutput:
    files_created: list[str] = field(default_factory=list)
    files_modified: list[str] = field(default_factory=list)
    summary: str = ""
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class ResultMessage:
    task_id: str
    worker_id: str
    status: TaskStatus
    output: TaskOutput = field(default_factory=TaskOutput)
    error: str | None = None
    completed_at: str = field(default_factory=_now_iso)

    def to_json(self) -> str:
        d = asdict(self)
        d["status"] = self.status.value
        return json.dumps(d, ensure_ascii=False)

    @classmethod
    def from_json(cls, raw: str | bytes) -> ResultMessage:
        d = json.loads(raw)
        d["status"] = TaskStatus(d["status"])
        d["output"] = TaskOutput(**d["output"])
        return cls(**d)


@dataclass
class EventMessage:
    event_type: EventType
    message: str
    task_id: str | None = None
    worker_id: str | None = None
    details: str = ""
    timestamp: str = field(default_factory=_now_iso)

    def to_json(self) -> str:
        d = asdict(self)
        d["event_type"] = self.event_type.value
        return json.dumps(d, ensure_ascii=False)

    @classmethod
    def from_json(cls, raw: str | bytes) -> EventMessage:
        d = json.loads(raw)
        d["event_type"] = EventType(d["event_type"])
        return cls(**d)


@dataclass
class WorkerStatus:
    worker_id: str
    status: str = "idle"
    current_task: str | None = None
    last_heartbeat: str = field(default_factory=_now_iso)

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    @classmethod
    def from_json(cls, raw: str | bytes) -> WorkerStatus:
        return cls(**json.loads(raw))
