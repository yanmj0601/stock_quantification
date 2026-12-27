"""课题下的只追加实验。仅发布显式选择的结构化结果和文本附件。"""
from datetime import date
import hashlib
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StringConstraints, model_validator

from evoquant.services.research_log import append_note
from evoquant.storage import PostgreSQLStore, dumps, loads

Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=140)]
Digest = Annotated[str, StringConstraints(pattern=r'^[a-f0-9]{64}$')]
Cell = FiniteFloat | Annotated[str, StringConstraints(max_length=1000)]


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)


class Observation(Strict):
    session: date
    equity: FiniteFloat = Field(gt=0)
    benchmark: FiniteFloat | None = Field(default=None, gt=0)


class Results(Strict):
    metrics: dict[Label, Cell] = Field(default_factory=dict, max_length=60)
    curve: list[Observation] = Field(default_factory=list, max_length=10000)
    sensitivity: list[dict[Label, Cell]] = Field(default_factory=list, max_length=500)
    examples: list[dict[Label, Cell]] = Field(default_factory=list, max_length=500)

    @model_validator(mode='after')
    def check_curve(self) -> Self:
        for rows in (self.sensitivity, self.examples):
            if len({name for row in rows for name in row}) > 60:
                raise ValueError('单个结果表最多展示 60 列')
        days = [item.session for item in self.curve]
        if days != sorted(set(days)):
            raise ValueError('曲线交易日必须严格递增')
        if len({item.benchmark is None for item in self.curve}) > 1:
            raise ValueError('基准必须覆盖全部观测日或留空')
        return self


class Experiment(Strict):
    id: str = Field(pattern=r'^exp_[a-f0-9]{12}$')
    topic_id: str = Field(pattern=r'^topic_[a-f0-9]{12}$')
    title: Label
    hypothesis: str = Field(max_length=4000)
    command: str = Field(max_length=2000)
    sample: str = Field(max_length=2000)
    limitations: str = Field(default='', max_length=4000)
    bottleneck: str = Field(default='', max_length=4000)
    next_step: str = Field(default='', max_length=4000)
    strategy_key: str | None = Field(default=None, max_length=100)
    inputs: dict[Label, Digest] = Field(min_length=1, max_length=100)
    revision: str = Field(max_length=80)
    files: dict[Label, Digest] = Field(max_length=300)
    report: str = Field(min_length=1, max_length=100000)
    results: Results
    attachments: dict[Label, str] = Field(default_factory=dict, max_length=10)

    @model_validator(mode='after')
    def check(self) -> Self:
        if not all(t.strip() for t in (self.sample, self.hypothesis, self.command, self.report)):
            raise ValueError('请补充样本、假设、复现命令与报告')
        if not self.results.curve and not self.results.metrics and not self.results.examples and not self.results.sensitivity:
            raise ValueError('请至少提供一项实验结果')
        return self


class ExperimentSummary(BaseModel):
    id: str
    seq: int
    title: str
    created_at: str
    digest: str


class Publication(ExperimentSummary):
    experiment: Experiment


class Experiments:
    def __init__(self, store: PostgreSQLStore):
        self.store = store

    def publish(self, experiment: Experiment) -> dict:
        payload = dumps(experiment.model_dump(mode='json'))
        if len(payload.encode()) > 2_000_000 or '\x00' in experiment.title:
            raise ValueError('实验内容无效或超过 2 MB')
        digest = hashlib.sha256(payload.encode()).hexdigest()
        with self.store.connection() as conn:
            # 幂等检查和讨论序号分配共用课题锁，网络中断后可原样重发。
            if not conn.execute('SELECT id FROM research_topics WHERE id=? FOR UPDATE',
                                (experiment.topic_id,)).fetchone():
                raise KeyError('研究课题不存在')
            prior = conn.execute("""SELECT id,seq,title,created_at,digest
                                    FROM research_experiments WHERE id=?""", (experiment.id,)).fetchone()
            if prior:
                if prior['digest'] != digest:
                    raise ValueError('编号已发布，变更内容请新建实验')
                return dict(prior)
            text = f'{experiment.title} · {experiment.id}\n{experiment.hypothesis}'
            if experiment.next_step:
                text += f'\n下一步　{experiment.next_step}'
            note = append_note(conn, experiment.topic_id, 'experiment', 'Codex', text)
            row = conn.execute("""
                INSERT INTO research_experiments(id,topic_id,seq,title,digest,payload,created_at)
                VALUES (?,?,?,?,?,?,?) RETURNING id,seq,title,created_at,digest
            """, (experiment.id, experiment.topic_id, note['seq'], experiment.title, digest,
                  payload, note['created_at'])).fetchone()
            return dict(row)

    def list(self, topic_id: str) -> list[dict]:
        with self.store.connection() as conn:
            if not conn.execute('SELECT 1 FROM research_topics WHERE id=?', (topic_id,)).fetchone():
                raise KeyError('研究课题不存在')
            rows = conn.execute("""SELECT id,seq,title,created_at,digest FROM research_experiments
                                   WHERE topic_id=? ORDER BY seq DESC""", (topic_id,)).fetchall()
            return [dict(r) for r in rows]

    def read(self, topic_id: str, experiment_id: str) -> dict:
        with self.store.connection() as conn:
            row = conn.execute("""SELECT id,seq,title,created_at,digest,payload FROM research_experiments
                                  WHERE topic_id=? AND id=?""", (topic_id, experiment_id)).fetchone()
            if not row:
                raise KeyError('本课题没有该实验')
            result = dict(row)
            payload = result.pop('payload')
            if hashlib.sha256(payload.encode()).hexdigest() != result['digest']:
                raise RuntimeError('已发布实验摘要校验失败')
            return dict(**result, experiment=loads(payload))
