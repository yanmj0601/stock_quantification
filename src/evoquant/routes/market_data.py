from __future__ import annotations
from functools import lru_cache
from datetime import timedelta
from typing import Any, Literal
from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from evoquant.domain import Market
from evoquant.services.security_lifecycle import Lifecycle, LifecycleReport
from evoquant.services.task_runs import TaskRunService
from evoquant.services.bar_sync import BarSyncJobService
from evoquant.data_health_schemas import DataHealthOverview
from evoquant.services.instruments import InstrumentMaster
from evoquant.services.market_data import MarketDataService, closed_daily_end
from evoquant.services.scheduler import SchedulerService
from evoquant.services.stock_pool import StockPoolService
from evoquant.services.instrument_favorites import InstrumentFavoriteService
from evoquant.services.manual_instruments import ManualInstrumentService
from evoquant.services.data_overview import DataOverviewService, has_recent_progress
from evoquant.providers.index_universe import US_INDEXES, CN_INDEXES
from evoquant.routes.schemas import (
    BarSyncJobCreate, BarSyncRetryCreate, ManualInstrumentCreate, ScheduleUpdate,
)
from evoquant.routes.dependencies import _store, _provider_factory, _index_id, _run_bar_sync_job, _instrument_record, _jsonable


def register_routes(app: FastAPI) -> None:
    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @lru_cache(maxsize=1)
    def overview_service(store):
        return DataOverviewService(store)

    @app.get("/api/data-health", response_model=DataHealthOverview)
    def data_health() -> dict[str, Any]:
        return {**overview_service(_store(app)).overview(), 'scheduler_owner': app.state.scheduler_owner}

    @app.get("/api/data-sync/lifecycle", response_model=LifecycleReport)
    def security_lifecycle() -> dict[str, Any]:
        return Lifecycle(_store(app)).report()

    @app.get("/api/data-sync/jobs")
    def list_data_sync_jobs(summary: bool = False, limit: int = Query(default=50, ge=1, le=200)) -> list[dict[str, Any]]:
        service = MarketDataService(_store(app))
        return service.list_sync_job_summaries(limit) if summary else _jsonable(service.list_sync_jobs())

    @app.get("/api/data-sync/bar-jobs")
    def list_bar_sync_jobs(summary: bool = False, limit: int = Query(default=50, ge=1, le=200)) -> list[dict[str, Any]]:
        service = BarSyncJobService(_store(app))
        return service.list_job_summaries(limit) if summary else _jsonable(service.list_jobs())

    @app.post("/api/data-sync/bar-jobs/{job_id}/retry", status_code=201)
    def retry_bar_sync_job(
        job_id: str,
        payload: BarSyncRetryCreate,
        background_tasks: BackgroundTasks,
    ) -> dict[str, Any]:
        try:
            job, created = BarSyncJobService(_store(app)).retry_or_reuse(
                job_id,
                batch_size=payload.batch_size,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="bar sync job not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if created:
            background_tasks.add_task(_run_bar_sync_job, app, job.id, job.market)
        return _jsonable(job)

    @app.get("/api/data-sync/bar-jobs/{job_id}")
    def get_bar_sync_job(job_id: str) -> dict[str, Any]:
        try:
            job = BarSyncJobService(_store(app)).get_job(job_id)
            payload = {key: _jsonable(getattr(job, key)) for key in (
                'id', 'market', 'mode', 'status', 'total_symbols', 'completed_symbols',
                'success_symbols', 'failed_symbols', 'progress', 'updated_at')}
            tasks = TaskRunService(_store(app))
            payload['task'] = tasks.summary(tasks.for_resource(job_id))
            if payload['task']:
                payload['status'] = BarSyncJobService(_store(app)).get_job(job_id).status
            elif job.status in {'queued', 'running'} and not has_recent_progress(job.updated_at):
                payload['status'] = 'interrupted'
            return payload
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="bar sync job not found") from exc

    @app.get("/api/instruments/page")
    def instrument_page(
        request: Request,
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=50, ge=1, le=200),
        market: Market | None = None,
        q: str = Query(default="", max_length=100),
        manual_only: bool = False,
        favorites_only: bool = False,
        dynamic: Literal["members", "pending", "exits"] | None = None,
    ) -> dict[str, Any]:
        if dynamic:
            if manual_only or favorites_only or market not in (None, Market.US):
                raise HTTPException(status_code=400, detail="美股动态池不能与其他市场、自选或收藏同时筛选")
            return StockPoolService(_store(app)).dynamic_page(
                page=page, page_size=page_size, market=market, query=q, view=dynamic)
        return StockPoolService(_store(app)).page(
            page=page, page_size=page_size, market=market, query=q, manual_only=manual_only,
            username=request.state.user['username'], favorites_only=favorites_only)

    @app.post("/api/instruments/manual", status_code=201)
    def add_manual_instrument(payload: ManualInstrumentCreate) -> dict[str, Any]:
        try:
            return ManualInstrumentService(_store(app)).add(
                payload.market, payload.symbol, _provider_factory(app)(payload.market), name=payload.name)
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/instruments/manual/{market}/{symbol}", status_code=204)
    def remove_manual_instrument(market: Market, symbol: str) -> None:
        try:
            ManualInstrumentService(_store(app)).remove(market, symbol)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="未找到手动关注的股票") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/instruments/{market}/{symbol}/favorite", status_code=201)
    def add_instrument_favorite(market: Market, symbol: str, request: Request) -> dict[str, Any]:
        try:
            return InstrumentFavoriteService(_store(app)).add(request.state.user['username'], market, symbol)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="股票不在当前股票池中") from exc

    @app.delete("/api/instruments/{market}/{symbol}/favorite", status_code=204)
    def remove_instrument_favorite(market: Market, symbol: str, request: Request) -> None:
        InstrumentFavoriteService(_store(app)).remove(request.state.user['username'], market, symbol)

    @app.post("/api/data-sync/{market}", status_code=201)
    def start_data_sync(market: Market) -> dict[str, Any]:
        if market not in {Market.US, Market.CN}:
            raise HTTPException(status_code=400, detail=f"{market.value} sync is not supported yet")
        try:
            end = closed_daily_end(market)
            provider = _provider_factory(app)(market)
            instruments = provider.sync_instruments(_index_id(market))
            if not instruments:
                raise RuntimeError(f"{market.value} provider returned no instruments")
            InstrumentMaster(_store(app)).replace_universe(market,
                [_instrument_record(item) for item in instruments]
            )
            symbols = [item.symbol for item in instruments if item.tradable]
            job = MarketDataService(_store(app)).sync_bars(
                provider,
                symbols,
                market,
                end - timedelta(days=365 * 5),
                end,
            )
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _jsonable(job)

    @app.post("/api/data-sync/{market}/instruments", status_code=201)
    def sync_instruments_only(market: Market) -> dict[str, Any]:
        if market not in {Market.US, Market.CN}:
            raise HTTPException(status_code=400, detail=f"{market.value} sync is not supported yet")
        try:
            provider = _provider_factory(app)(market)
            instruments = provider.sync_instruments(_index_id(market))
            if not instruments:
                raise RuntimeError(f"{market.value} provider returned no instruments")
            InstrumentMaster(_store(app)).replace_universe(market,
                [_instrument_record(item) for item in instruments]
            )
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "market": market.value,
            "provider": provider.name,
            "instrument_count": len(instruments),
        }

    @app.post("/api/data-sync/{market}/bars/jobs", status_code=201)
    def create_bar_sync_job(
        market: Market,
        payload: BarSyncJobCreate,
        background_tasks: BackgroundTasks,
    ) -> dict[str, Any]:
        if market not in {Market.US, Market.CN}:
            raise HTTPException(status_code=400, detail=f"{market.value} sync is not supported yet")
        try:
            store = _store(app)
            master = InstrumentMaster(store)
            existing = master.list_by_market(market)

            # 指数范围不匹配时更新，不能因小型指数池不足1000只而恢复全市场。
            expected = set(US_INDEXES if market is Market.US else CN_INDEXES)
            active = [item for item in existing if item.tradable]
            if {item.index_membership for item in active if item.index_membership} != expected:
                provider = _provider_factory(app)(market)
                instruments = provider.sync_instruments(_index_id(market))
                if instruments:
                    master.replace_universe(market, [_instrument_record(item) for item in instruments])

            job = BarSyncJobService(store).create_job(
                market,
                mode=payload.mode,
                batch_size=payload.batch_size,
            )
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        background_tasks.add_task(_run_bar_sync_job, app, job.id, market)
        return _jsonable(job)

    @app.get("/api/schedules")
    def list_schedules() -> list[dict[str, Any]]:
        return _jsonable(SchedulerService(_store(app)).list_configs())

    @app.patch("/api/schedules/{market}")
    def update_schedule(market: Market, payload: ScheduleUpdate) -> dict[str, Any]:
        if market not in {Market.US, Market.CN}:
            raise HTTPException(status_code=400, detail=f"{market.value} schedule is not supported yet")
        return _jsonable(SchedulerService(_store(app)).set_enabled(market, payload.enabled))
