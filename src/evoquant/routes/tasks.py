from __future__ import annotations
from typing import Any, Literal
from fastapi import BackgroundTasks, FastAPI, HTTPException, Query
from evoquant.task_schemas import TaskSummary, TaskDetail
from evoquant.services.task_runs import TaskRunService
from evoquant.services.bar_sync import BarSyncJobService
from evoquant.routes.dependencies import _store, _run_bar_sync_job


def register_routes(app: FastAPI) -> None:
    @app.get('/api/tasks',response_model=list[TaskSummary])
    def list_tasks(kind: Literal['bar_sync','signal_scan','backtest'] | None = None,
                   limit: int = Query(default=50,ge=1,le=200)) -> list[dict[str,Any]]:
        return TaskRunService(_store(app)).list(kind,limit)

    @app.get('/api/tasks/{task_id}',response_model=TaskDetail)
    def get_task(task_id: str) -> dict[str,Any]:
        try:
            return TaskRunService(_store(app)).get(task_id)
        except KeyError as exc:
            raise HTTPException(status_code=404,detail='任务不存在') from exc

    @app.post('/api/tasks/{task_id}/cancel',response_model=TaskDetail)
    def cancel_task(task_id: str) -> dict[str,Any]:
        try:
            return TaskRunService(_store(app)).cancel(task_id)
        except KeyError as exc:
            raise HTTPException(status_code=404,detail='任务不存在') from exc

    @app.post('/api/tasks/{task_id}/retry',status_code=202,response_model=TaskDetail)
    def retry_task(task_id: str, background_tasks: BackgroundTasks) -> dict[str,Any]:
        tasks = TaskRunService(_store(app))
        try:
            source = tasks.get(task_id)
            if source['status'] in ('queued','running','cancelling'):
                raise ValueError('只有已结束的任务可以重试')
            if source['kind'] != 'bar_sync':
                raise HTTPException(410, '旧策略任务已停用，请提交新的代码策略实验')
            job, created = BarSyncJobService(_store(app)).retry_or_reuse(
                source['resource_id'], task_id=task_id,
            )
            if created:
                background_tasks.add_task(_run_bar_sync_job, app, job.id, job.market)
            return tasks.for_resource(job.id)
        except KeyError as exc:
            raise HTTPException(status_code=404,detail='任务不存在') from exc
        except ValueError as exc:
            raise HTTPException(status_code=400,detail=str(exc)) from exc
