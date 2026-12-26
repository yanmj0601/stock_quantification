from __future__ import annotations
from typing import Any
from fastapi import FastAPI, HTTPException, Request
from evoquant.domain import Market, utc_now
from evoquant.services.robot_quality import diagnose
from evoquant.services.scheduler import SchedulerService
from evoquant.services.kline_completeness import latest_completed_session
from evoquant.services.timing_publication import daily_summary, read_publication
from evoquant.routes.schemas import ScheduleUpdate
from evoquant.routes.dependencies import _store, _jsonable


def register_routes(app: FastAPI) -> None:
    @app.get('/api/timing/signals')
    def daily_signals() -> dict:
        """读取当前模拟快照。锁定版提供课题、版本和训练截止日，过期时只返回元数据。"""
        expected = latest_completed_session(Market.US, utc_now())
        day = expected.isoformat() if expected else ''
        meta, states = daily_summary(read_publication(), day)
        return dict(meta, items=[dict(symbol=symbol, signal=state)
                                 for symbol, state in sorted(states.items()) if state])

    @app.get('/api/timing/history/{market}/{symbol}', responses={
        400: {'description': '不支持的市场或查询参数'},
        404: {'description': '没有覆盖该股票的正式快照'},
        409: {'description': '指定的发布快照已经变更'},
    })
    def get_timing_history(
        market: Market, symbol: str, request: Request, publication_id: str | None = None,
    ) -> dict[str, Any]:
        """只返回所选模拟快照中的买卖点。锁定版同时返回所属课题和训练截止日。"""
        if market not in (Market.US, Market.CN):
            raise HTTPException(status_code=400, detail='仅支持美股和 A 股')
        # 老链接可能指定了其他信号来源，避免把正式快照误标成旧结果。
        if request.query_params.keys() - {'publication_id'}:
            raise HTTPException(status_code=400, detail='买卖点只支持按发布快照查询，请刷新页面')
        symbol = symbol.strip().upper()
        snapshot = read_publication()
        if publication_id is not None and (
            not snapshot or snapshot['publication_id'] != publication_id or snapshot['market'] != market.value
        ):
            raise HTTPException(status_code=409, detail='策略快照已更新，请刷新当前页面')
        if (not snapshot or snapshot['market'] != market.value
                or (publication_id is None and not snapshot.get('robot_default'))
                or symbol not in snapshot['history']):
            raise HTTPException(status_code=404, detail='正式机器人暂未覆盖该股票')
        items = snapshot['history'][symbol]
        expected = latest_completed_session(market, utc_now())
        fresh = bool(expected and items['candles'] and items['candles'][-1][0] == expected.isoformat())
        return {**items, 'quality': diagnose(items['candles'], items['points'],
                                            breaks={a for a, _ in items.get('spans', [])[1:]}),
                'rule_version': snapshot['version'], 'source': 'published',
                'strategy_name': snapshot.get('name'), 'mode': snapshot.get('mode'),
                'study_id': snapshot.get('study_id'), 'training_end': snapshot.get('training_end'),
                'publication_id': snapshot['publication_id'],
                'as_of_date': snapshot['as_of_date'],
                'latest': {'state': 'watching' if fresh else 'data_blocked',
                           'expected_session': expected.isoformat() if expected else None,
                           'reason': '' if fresh else '该股发布快照未覆盖最新已收盘日线'}}

    @app.get("/api/schedules")
    def list_schedules() -> list[dict[str, Any]]:
        return _jsonable(SchedulerService(_store(app)).list_configs())

    @app.patch("/api/schedules/{market}")
    def update_schedule(market: Market, payload: ScheduleUpdate) -> dict[str, Any]:
        if market not in {Market.US, Market.CN}:
            raise HTTPException(status_code=400, detail=f"{market.value} schedule is not supported yet")
        return _jsonable(SchedulerService(_store(app)).set_enabled(market, payload.enabled))
