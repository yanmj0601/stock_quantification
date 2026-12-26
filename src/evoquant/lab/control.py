"""每个课题一条带预算的事件流。文件锁覆盖读、校验、原子替换。"""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
from typing import Iterator, Literal

from pydantic import BaseModel, ConfigDict, Field

from evoquant.research.inputs import fingerprint, save

ROLES = [dict(id=key, name=name, duty=duty) for key, name, duty in (
    ('lead', '研究负责人', '登记目标和预算，选择研究方向与停止时机'),
    ('market', '市场环境研究员', '研究指数趋势、波动与市场风险'),
    ('timing', '单股择时研究员', '跨股票研究趋势判断和动态加减仓'),
    ('selection', '行业与选股研究员', '核对历史行业覆盖，设计横截面排序'),
    ('portfolio', '组合管理研究员', '研究资金配置、换仓与回撤'),
    ('engineer', '策略工程师', '实现受限策略，冻结公式与输入'),
    ('analyst', '实验分析师', '比较训练结果，记录失败与下一步'),
    ('reviewer', '独立评审员', '独立核验锁定版本，结论仅供人工审阅'),
)]
KEY = r'^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$'
FINAL = {'locked', 'cancelled', 'no_candidate'}


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, str_strip_whitespace=True, allow_inf_nan=False)


class Ticket(Strict):
    id: str = Field(pattern=KEY)
    track: Literal['timing', 'portfolio']
    objective: str = Field(min_length=1, max_length=1000)
    title: str = Field(min_length=1, max_length=120)
    budget: int = Field(ge=1, le=100)
    patience: int = Field(default=4, ge=1, le=100)
    slot: Literal['model', 'exit', 'rank'] = 'model'
    max_drawdown: float = Field(default=.30, gt=0, lt=1)
    hard_stop: float = Field(default=.18, gt=0, lt=1)
    min_improvement: float = Field(default=.002, ge=0, lt=1)


class Proposal(Strict):
    hypothesis: str = Field(min_length=1, max_length=500)
    formula: str = Field(min_length=1, max_length=1200)
    rebalance: int = Field(default=10, ge=1, le=63)
    max_positions: int = Field(default=12, ge=6, le=15)
    overlay: bool = False
    summaries: dict[str, str] = Field(default_factory=dict, max_length=6)


def next_action(*, remaining: int, qualified: int, paused: bool) -> str:
    if remaining < 0 or qualified < 0:
        raise ValueError('预算及合格数量不能为负')
    if paused:
        return 'paused'
    if remaining:
        return 'propose'
    return 'lock' if qualified else 'no_candidate'


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def event(state: dict, role: str, kind: str, summary: str, version: str | None = None) -> None:
    state['updated_at'] = now()
    item = dict(at=state['updated_at'], role=role, kind=kind, summary=summary)
    if version:
        item['version'] = version
    state['events'].append(item)


def key(value: str) -> str:
    if not re.fullmatch(KEY, value):
        raise ValueError('非法研究标识')
    return value


@contextmanager
def lock(path: Path, *, block: bool = True) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a') as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | (0 if block else fcntl.LOCK_NB))
        except BlockingIOError as exc:
            raise RuntimeError('执行器正在运行') from exc
        yield


def _stop(s: dict) -> None:
    if s['status'] in FINAL or s['inflight']:
        return
    good = [r for r in s['rounds'] if r['qualified']]
    left = 0 if s['stale'] >= s['patience'] else s['budget'] - s['used']
    action = next_action(remaining=left, qualified=len(good), paused=s['status'] == 'paused')
    if action in ('propose', 'paused'):
        return
    why = '连续无改善' if s['stale'] >= s['patience'] else '轮次预算用尽'
    if action == 'lock':
        winner = max(good, key=lambda r: r['rank'])
        s['selected'], s['status'] = winner['version'], 'locked'
        event(s, 'lead', 'locked', f'{why}，锁定候选供独立审阅', s['selected'])
    else:
        s['status'] = 'no_candidate'
        event(s, 'lead', 'no_candidate', f'{why}，没有达到准入标准的候选，保留原版')


class Journal:
    def __init__(self, root: Path | None = None):
        self.root = root or Path(os.getenv('EVOQUANT_LAB_ROOT', 'var/lab'))

    def folder(self, name: str) -> Path:
        return self.root / 'studies' / key(name)

    def raw(self, name: str) -> dict:
        try:
            return json.loads((self.folder(name) / 'state.json').read_bytes())
        except FileNotFoundError as exc:
            raise KeyError('课题不存在') from exc

    @contextmanager
    def edit(self, name: str) -> Iterator[dict]:
        folder = self.folder(name)
        if not folder.exists():
            raise KeyError('课题不存在')
        with lock(folder / 'change.lock'):
            s = self.raw(name)
            yield s
            _stop(s)
            save(folder / 'state.json', s, replace=True)

    def create(self, ticket: Ticket, snapshot: str) -> dict:
        if (ticket.track, ticket.slot) in {('portfolio', 'exit'), ('timing', 'rank')}:
            raise ValueError('研究线与可改范围不符')
        s = dict(**ticket.model_dump(), snapshot=snapshot, used=0, stale=0, status='active',
                 events=[], rounds=[], memory=[], selected=None, inflight=None, attempts=[])
        event(s, 'lead', 'created', f'{ticket.objective}。预算 {ticket.budget} 轮，变更范围 {ticket.slot}')
        try:
            save(self.folder(ticket.id) / 'state.json', s)
        except FileExistsError as exc:
            raise RuntimeError('课题编号重复') from exc
        return self.read(ticket.id)

    def list(self) -> list[dict]:
        keys = ('id', 'track', 'objective', 'title', 'status', 'budget', 'used', 'updated_at', 'selected')
        items = [{k: s[k] for k in keys} for path in (self.root / 'studies').glob('*/state.json')
                 if re.fullmatch(KEY, path.parent.name) for s in [self.raw(path.parent.name)]]
        return sorted(items, key=lambda s: s['updated_at'], reverse=True)

    def read(self, name: str) -> dict:
        s = self.raw(name)
        context = {k: s[k] for k in ('id', 'track', 'objective', 'slot', 'budget', 'used', 'status',
                                       'max_drawdown', 'hard_stop', 'min_improvement', 'snapshot')}
        context['guidance'] = [e['summary'] for e in s['events'] if e['kind'] == 'guide'][-5:]
        context['training'] = s['rounds'][-3:]
        context['memory'] = s['memory'][-6:]
        s['context'] = json.dumps(context, ensure_ascii=False, indent=2)
        return s

    def control(self, name: str, action: str, note: str, user: str) -> dict:
        changes = {'pause': ('active', 'paused', '暂停'), 'resume': ('paused', 'active', '恢复'),
                   'cancel': (None, 'cancelled', '终止')}
        with self.edit(name) as s:
            if s['status'] in FINAL:
                raise RuntimeError('已结束的课题不能重启')
            if action == 'guide' and note.strip():
                event(s, 'human', 'guide', f'{user} · 第 {s["used"]+1} 轮起 · {note}')
            elif action in changes:
                required, status, title = changes[action]
                if required and s['status'] != required:
                    raise RuntimeError('无效的研究状态转换')
                s['status'] = status
                event(s, 'human', status if status != 'active' else 'resumed', f'{user} · {title} {note}')
            else:
                raise ValueError('需要有效动作和引导')
        return self.read(name)

    def start(self, name: str, proposal: Proposal) -> str:
        with self.edit(name) as s:
            if s['status'] != 'active' or s['inflight'] or s['used'] >= s['budget']:
                raise RuntimeError('课题未就绪或预算已耗尽')
            code = proposal.model_dump(exclude={'hypothesis', 'summaries'})
            if (s['track'] == 'timing' or s['slot'] == 'rank') and (
                    code['rebalance'] != 10 or code['max_positions'] != 12 or code['overlay']):
                raise ValueError('锁定范围内不能改变组合配置')
            version = fingerprint([s['snapshot'], s.get('protocol'), s['track'], s['slot'], s['hard_stop'], code])[:20]
            if version in s['attempts']:
                raise ValueError('重复候选')
            s['attempts'].append(version)
            s['used'] += 1
            s['inflight'] = dict(version=version, **proposal.model_dump())
            for role, summary in proposal.summaries.items():
                allowed = {'timing'} if s['track'] == 'timing' else {'selection', 'portfolio'}
                if role not in allowed | {'lead', 'market', 'engineer', 'analyst'} or len(summary) > 800:
                    raise ValueError('摘要角色或长度越界')
                event(s, role, 'summary', summary, version)
            role = 'timing' if s['track'] == 'timing' else 'selection'
            event(s, role, 'hypothesis', proposal.hypothesis, version)
            event(s, 'engineer', 'started', f'第 {s["used"]} 轮 · 冻结策略与训练输入', version)
        return version

    def finish(self, name: str, version: str, metrics: dict, baseline: dict, reasons: list,
               changes: str, artifact: str = '') -> None:
        with self.edit(name) as s:
            run = s['inflight']
            if not run or version != run['version']:
                raise RuntimeError('轮次不匹配')
            s['inflight'] = None
            if s['status'] == 'cancelled':
                return
            rank = [metrics['annual'], metrics.get('worst_fold_excess', 0), -metrics.get('max_drawdown', 0)]
            if s['track'] == 'portfolio':
                rank[:2] = rank[1::-1]
            best = max((r['rank'] for r in s['rounds'] if r['qualified']), default=[])
            s['stale'] = 0 if not reasons and rank > best else s['stale'] + 1
            s['rounds'].append(dict(version=version, hypothesis=run['hypothesis'], changes=changes,
                                    metrics=metrics, baseline=baseline, qualified=not reasons,
                                    reasons=reasons, rank=rank, strategy=run, artifact=artifact))
            summary = f"年化 {metrics['annual']:.2%}，对照 {baseline['annual']:.2%}。" + (
                '、'.join(reasons) if reasons else '达到训练准入条件')
            event(s, 'analyst', 'result', summary, version)
            s['memory'].append(run['hypothesis'] + ' → ' + summary)

    def recover(self, name: str, message: str = '中断恢复，已占用的轮次不重复申请') -> None:
        with self.edit(name) as s:
            if s['inflight']:
                event(s, 'engineer', 'failed', message, s['inflight']['version'])
                s['stale'] += 1
                s['inflight'] = None
