"""研究中心提供记录和讨论。模型与工具由本机 Codex 会话管理。"""
from contextlib import contextmanager
from typing import Iterator

from fastapi import FastAPI, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from evoquant.routes.dependencies import _store
from evoquant.services.experiments import Experiments, ExperimentSummary, Publication
from evoquant.services.research_log import ResearchLog


class TopicCreate(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=180)
    content: str = Field(min_length=1, max_length=20000)


class CommentCreate(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    content: str = Field(min_length=1, max_length=20000)
    reply_to: int | None = Field(default=None, ge=1, strict=True)


class TopicSummary(BaseModel):
    id: str
    title: str
    updated_at: str
    count: int


class Note(BaseModel):
    seq: int
    kind: str
    author: str
    content: str
    created_at: str
    reply_to: int | None


class TopicDetail(TopicSummary):
    notes: list[Note]


def _admin(request: Request) -> str:
    if request.state.user['role'] != 'admin':
        raise HTTPException(403, '需要管理员权限')
    return request.state.user['username']


@contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
    except KeyError as exc:
        raise HTTPException(404, exc.args[0]) from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(400, str(exc)) from exc


def register_routes(app: FastAPI) -> None:
    @app.get('/api/research-topics', response_model=list[TopicSummary])
    def topics() -> list[dict]:
        return ResearchLog(_store(app)).topics()

    @app.post('/api/research-topics', status_code=201, response_model=TopicSummary)
    def create_topic(body: TopicCreate, request: Request) -> dict:
        author = _admin(request)
        with _errors():
            return ResearchLog(_store(app)).create(body.title, body.content, author)

    @app.get('/api/research-topics/{topic_id}', response_model=TopicDetail)
    def read_topic(topic_id: str, after: int = Query(default=0, ge=0, le=2**63-1)) -> dict:
        with _errors():
            return ResearchLog(_store(app)).read(topic_id, after)

    @app.post('/api/research-topics/{topic_id}/notes', status_code=201, response_model=Note)
    def comment(topic_id: str, body: CommentCreate, request: Request) -> dict:
        author = _admin(request)
        with _errors():
            return ResearchLog(_store(app)).append(topic_id, 'comment', author, body.content, body.reply_to)

    @app.get('/api/research-topics/{topic_id}/experiments', response_model=list[ExperimentSummary])
    def list_experiments(topic_id: str) -> list[dict]:
        with _errors():
            return Experiments(_store(app)).list(topic_id)

    @app.get('/api/research-topics/{topic_id}/experiments/{experiment_id}', response_model=Publication)
    def read_experiment(topic_id: str, experiment_id: str) -> dict:
        with _errors():
            return Experiments(_store(app)).read(topic_id, experiment_id)
