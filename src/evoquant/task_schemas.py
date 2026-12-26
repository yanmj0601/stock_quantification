"""跨业务任务的公开查询契约。"""
from typing import Any, Literal
from pydantic import BaseModel

TaskStatus = Literal['queued','running','cancelling','succeeded','partial','blocked','failed','cancelled','timed_out','interrupted']
TaskKind = Literal['bar_sync','signal_scan','backtest']


class TaskSummary(BaseModel):
    id: str
    kind: TaskKind
    resource_id: str | None
    status: TaskStatus
    phase: str
    progress_completed: int
    progress_total: int | None
    progress_unit: str | None
    progress: float | None
    heartbeat_at: str
    deadline_at: str
    cancel_requested_at: str | None
    retry_of: str | None
    error_code: str | None
    error_message: str | None
    created_at: str
    updated_at: str
    started_at: str | None
    finished_at: str | None


class TaskDetail(TaskSummary):
    input: dict[str, Any]
