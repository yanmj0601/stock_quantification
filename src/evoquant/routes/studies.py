"""网页只读研究产物、登记人工控制与批准意见，不能执行策略代码。"""
from contextlib import contextmanager
from typing import Iterator, Literal

from fastapi import FastAPI, HTTPException, Request
from pydantic import Field, model_validator

from evoquant.lab.artifacts import read_round
from evoquant.lab.agents import ROLES
from evoquant.lab.control import Journal, Strict
from evoquant.lab.campaign import Store, campaigns
from evoquant.lab.evaluator import summaries
from evoquant.lab.exploration_summary import catalog
from evoquant.lab.review import Review


class Control(Strict):
    action: Literal['pause', 'resume', 'cancel', 'guide']
    note: str = Field(default='', max_length=1000)

    @model_validator(mode='after')
    def require_note(self) -> 'Control':
        if self.action == 'guide' and not self.note:
            raise ValueError('引导内容不能为空')
        return self


class Decision(Strict):
    action: Literal['approve', 'reject', 'revoke']
    version: str = Field(min_length=1, max_length=64)
    snapshot: str = Field(min_length=1, max_length=128)
    note: str = Field(min_length=1, max_length=1000)


def _admin(request: Request) -> str:
    if request.state.user['role'] != 'admin':
        raise HTTPException(403, '需要管理员权限')
    return request.state.user['username']


@contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
    except KeyError as exc:
        raise HTTPException(404, str(exc.args[0])) from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(400, str(exc)) from exc


def register_routes(app: FastAPI) -> None:
    @app.get('/api/evaluation-audits')
    def evaluation_audits() -> dict:
        with _errors():
            return dict(runs=summaries(Journal().root))

    @app.get('/api/studies')
    def studies() -> dict:
        log = Journal()
        with _errors():
            return dict(roles=ROLES, campaigns=campaigns(log), **catalog(log))

    @app.post('/api/research-campaigns/{campaign_id}/controls')
    def control_campaign(campaign_id: str, body: Control, request: Request) -> dict:
        """仅控制已有计划，服务端不启动执行器。"""
        user = _admin(request)
        with _errors():
            return Store(Journal(), campaign_id).control(body.action, body.note, user)

    @app.get('/api/studies/{study_id}')
    def study(study_id: str) -> dict:
        with _errors():
            return Journal().read(study_id)

    @app.get('/api/studies/{study_id}/rounds/{version}')
    def study_round(study_id: str, version: str, symbol: str | None = None) -> dict:
        """指定 symbol 返回该轮训练股的版本、仓位净值、模拟成交和已核验的日线。缺原窗口时 candles 为空。"""
        with _errors():
            return read_round(Journal(), study_id, version, symbol)

    @app.post('/api/studies/{study_id}/controls')
    def control(study_id: str, body: Control, request: Request) -> dict:
        with _errors():
            return Journal().control(study_id, body.action, body.note, _admin(request))

    @app.get('/api/studies/{study_id}/review')
    def review(study_id: str, request: Request) -> dict:
        _admin(request)
        with _errors():
            return Review(Journal()).read(study_id)

    @app.post('/api/studies/{study_id}/decisions')
    def decide(study_id: str, body: Decision, request: Request) -> dict:
        with _errors():
            return Review(Journal()).decide(study_id, body.action, _admin(request), body.note,
                                            body.version, body.snapshot)
