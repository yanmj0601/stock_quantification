"""模拟账户与历史日报。策略仅由代码发布，网页仅能操作已登记的版本。"""
from datetime import date
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, StrictBool

from evoquant.routes.dependencies import _store
from evoquant.services.paper_ledger import Order
from evoquant.services.paper_reports import PaperReports
from evoquant.services.paper_runtime import PaperRuntime


class PaperSwitch(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: StrictBool


class Account(BaseModel):
    key: str
    name: str
    version: str
    description: str
    market: str
    symbols: list[str]
    benchmark: str
    capital: int
    fee_bps: int
    account_id: str | None
    available: bool
    enabled: bool
    status: Literal['paused', 'ready', 'running', 'waiting', 'current', 'error']
    message: str
    last_session: str | None
    checked_at: str | None
    changed_at: str | None
    changed_by: str | None
    equity: float
    daily_return: float | None


class Position(BaseModel):
    quantity: int
    cost: float
    close: float
    value: float
    profit: float
    days: int
    since: str


class Fill(Order):
    session: str
    decision: str
    side: Literal['buy', 'sell']
    price: float
    amount: float
    fee: float
    profit: float | None


class Candle(BaseModel):
    session: str
    open: float
    high: float
    low: float
    close: float


class Point(BaseModel):
    session: str
    equity: float
    daily_return: float
    benchmark: float


class PaperDay(Point):
    recorded_at: str
    cash: float
    daily_pnl: float
    realized: float
    positions: dict[str, Position]
    orders: list[Order]
    fills: list[Fill]
    notices: list[str]


class Metrics(BaseModel):
    drawdown: float
    turnover: float
    annualized: float | None
    win_rate: float | None
    payoff: float | None


class Report(BaseModel):
    account: Account
    day: PaperDay | None
    curve: list[Point]
    candles: list[Candle]
    fills: list[Fill]
    metrics: Metrics | None


def register_routes(app: FastAPI) -> None:
    path = '/api/paper-accounts'
    errors = {404: {'description': '策略或快照不存在'}, 400: {'description': '版本或标的无效'}}

    @app.get(path, response_model=list[Account])
    def paper_accounts() -> list[dict]:
        return PaperReports(_store(app)).accounts()

    @app.get(path + '/{key}', response_model=Report, responses=errors)
    def paper_report(key: str, session: date | None = None, symbol: str | None = None) -> dict:
        try:
            return PaperReports(_store(app)).detail(key, session, symbol)
        except KeyError as exc:
            raise HTTPException(404, exc.args[0]) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.patch(path + '/{key}', response_model=Account,
               responses={**errors, 403: {'description': '仅管理员可启停'}})
    def switch_paper_account(key: str, body: PaperSwitch, request: Request) -> dict:
        user = request.state.user
        if user['role'] != 'admin':
            raise HTTPException(403, '仅管理员可启停模拟账户')
        try:
            PaperRuntime(_store(app)).switch(key, body.enabled, user['username'])
        except KeyError as exc:
            raise HTTPException(404, exc.args[0]) from exc
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(400, str(exc)) from exc
        app.state.paper_wake.set()
        return PaperReports(_store(app)).account(key)
