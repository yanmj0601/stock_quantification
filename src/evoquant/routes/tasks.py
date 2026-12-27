"""行情同步任务的查询和控制。"""
from __future__ import annotations

from typing import Any

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query

from evoquant.routes.dependencies import _run_bar_sync_job, _store
from evoquant.services.bar_sync import BarSyncJobService
from evoquant.services.task_runs import ACTIVE, TaskRunService
from evoquant.task_schemas import TaskDetail, TaskKind, TaskSummary

NOT_FOUND = {404: {'description': '任务不存在'}}


def register_routes(app: FastAPI) -> None:
    @app.get('/api/tasks', response_model=list[TaskSummary])
    def list_tasks(kind: TaskKind = 'bar_sync',
                   limit: int = Query(default=50, ge=1, le=200)) -> list[dict[str, Any]]:
        """查询行情同步任务摘要。"""
        return TaskRunService(_store(app)).list(kind, limit)

    @app.get('/api/tasks/{task_id}', response_model=TaskDetail, responses=NOT_FOUND)
    def get_task(task_id: str) -> dict[str, Any]:
        """查询行情同步任务详情及已保存的输入。"""
        try:
            return TaskRunService(_store(app)).get(task_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail='任务不存在') from exc

    @app.post('/api/tasks/{task_id}/cancel', response_model=TaskDetail, responses=NOT_FOUND)
    def cancel_task(task_id: str) -> dict[str, Any]:
        """请求取消行情同步任务。"""
        try:
            return TaskRunService(_store(app)).cancel(task_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail='任务不存在') from exc

    @app.post('/api/tasks/{task_id}/retry', status_code=202, response_model=TaskDetail,
              responses={**NOT_FOUND, 400: {'description': '行情任务尚未结束或没有可重试的标的'}})
    def retry_task(task_id: str, background_tasks: BackgroundTasks) -> dict[str, Any]:
        """重试已结束的行情同步任务，复用进行中的重试。"""
        tasks = TaskRunService(_store(app))
        try:
            source = tasks.get(task_id)
            if source['status'] in ACTIVE:
                raise ValueError('只有已结束的任务可以重试')
            job, created = BarSyncJobService(_store(app)).retry_or_reuse(
                source['resource_id'], task_id=task_id,
            )
            if created:
                background_tasks.add_task(_run_bar_sync_job, app, job.id, job.market)
            return tasks.for_resource(job.id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail='任务不存在') from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
