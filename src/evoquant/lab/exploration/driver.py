"""单次隔离提案，三个独立课题交错执行。回测和归档串行复用冻结面板。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import logging
from pathlib import Path
from time import monotonic
from typing import Callable

from pydantic import Field

from evoquant.research.inputs import digest, fingerprint
from ..agents import DRIVER, _invoke
from ..control import KEY, Journal, Proposal, Strict, event, lock
from ..evaluation_v2.study import V2Engine, V2Ticket, protocol_for
from ..formula import calculate
from .policy import TRACKS, schedule
from .study import GuardedJournal, observation, request, sync, validate

LOGGER = logging.getLogger(__name__)


class Experiment(Strict):
    id: str = Field(pattern=KEY, max_length=59)
    source: str = Field(pattern=KEY)
    version: str = Field(pattern=KEY)
    budget: int = Field(ge=1, le=100)
    objective: str = Field(min_length=1, max_length=1000)


def propose(log: Journal, name: str, model: Callable, check: Callable) -> tuple[Proposal, GuardedJournal]:
    s = log.read(name)
    if s['status'] != 'active' or s['inflight']:
        raise RuntimeError('课题暂停或已有实验')
    x = s['exploration']
    nodes = [x['seed'], *x['nodes']]
    step = schedule(x['group'], nodes)
    prompt, context = request(s, nodes, step)
    repair = ''
    for _ in range(4):
        start = monotonic()
        valid = False
        error = ''
        payload = context + repair
        try:
            raw = model(prompt, payload)
            proposal = validate(json.loads(raw), nodes)
            check(proposal.formula)
            valid = True
        except (ValueError, ArithmeticError, RecursionError) as exc:
            error = str(exc).splitlines()[0][:150] or '请检查公式与 JSON 格式'
            repair = '\n上次提案无效，请重新设计。' + error
        finally:
            with log.edit(name) as current:
                fresh = s['updated_at'] == current['updated_at'] and current['status'] == 'active'
                current['exploration']['calls'].append(dict(
                    round=len(nodes), valid=valid and fresh, seconds=round(monotonic()-start, 2),
                    prompt=fingerprint([prompt, payload]), error=error if fresh else '指导或状态变化'))
        if not fresh:
            raise RuntimeError('人工指导或课题状态变化，停止旧方向')
        if valid:
            label = '、'.join(str(i) for i in step['parents'])
            summaries = dict(lead=f"调度 · {step['mode']}，父版本 {label}。{step['reason']}",
                             timing=f"{DRIVER} · {proposal.hypothesis}")
            return (proposal.model_copy(update=dict(summaries=summaries)),
                    GuardedJournal(log.root, s['updated_at'], step))
        LOGGER.warning('%s 提案未进入回测，%s', name, error)
    raise RuntimeError('提案连续四次无效，停止本次分派')


def run(config: Experiment, log: Journal, engine: V2Engine, limit: int,
        groups: str = 'ABC', model: Callable = _invoke) -> None:
    source = log.raw(config.source)
    if (source.get('selected') != config.version or source['status'] != 'locked'
            or source['snapshot'] != engine.identity or source['slot'] != 'model'):
        raise ValueError('需要显式匹配的锁定训练起点')
    row = next(r for r in source['rounds'] if r['version'] == config.version)
    seed, bits = observation(log, source, row, 0)
    code = {p.name: digest(p) for p in Path(__file__).parent.glob('*.py')}
    experiment = fingerprint([config.model_dump(), code, seed, DRIVER])
    names = {g: f'{config.id}-{g.lower()}' for g in groups}
    caches = {name: [bits] for name in names.values()}

    def check(formula: str) -> None:
        values = calculate(engine.panel, formula)
        if (values < 0).any().any() or (values > 1).any().any():
            raise ValueError('仓位必须在0到1之间')

    errors = []
    with ExitStack() as stack:
        for name in names.values():
            stack.enter_context(lock(log.folder(name)/'runner.lock', block=False))
        for group, name in names.items():
            ticket = V2Ticket(id=name, title=f'L3+ {group} · {TRACKS[group]}',
                              track='timing', evaluation='v2', slot='model', objective=config.objective,
                              budget=config.budget, patience=config.budget,
                              **{k: source[k] for k in ('hard_stop', 'min_improvement', 'max_drawdown')})
            if not (log.folder(name)/'state.json').exists():
                engine.register(log, ticket)
                with log.edit(name) as s:
                    s['exploration'] = dict(group=group, experiment=experiment, source=config.source,
                                            seed=seed, nodes=[], calls=[], dispatch={}, elites=[0])
                    event(s, 'lead', 'summary', f'从冻结训练版本 {config.version} 出发，'
                          f'起点标为 0，不占 {config.budget} 个新候选。仅单股研究员调用 Codex。')
            s = log.raw(name)
            if (s.get('exploration', {}).get('experiment') != experiment or
                    any(s.get(k) != v for k, v in ticket.model_dump().items()) or
                    s['protocol'] != protocol_for(s) or s['protocol'] != source['protocol']
                    or s['snapshot'] != engine.identity or s['exploration']['group'] != group):
                raise RuntimeError('实验计划、起点、协议或输入变化，不可接续')
            if s['inflight']:
                log.recover(name)
            sync(log, name, caches[name])

        # 并发的仅为各组 Codex 调用和语法预检，模型之间不共享任何研究记录。
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=3))
        pending = {}

        def dispatch(name: str) -> None:
            if log.raw(name)['status'] == 'active':
                pending[name] = pool.submit(propose, log, name, model, check)

        for name in names.values():
            dispatch(name)
        for turn in range(limit):
            for name in names.values():
                if name not in pending:
                    continue
                try:
                    idea, guarded = pending.pop(name).result()
                    engine.execute(guarded, name, idea)
                    sync(log, name, caches[name])
                    last = log.raw(name)['exploration']['nodes'][-1]
                    LOGGER.info('%s 第%d轮 %s V2=%s 准入=%s 重合=%.3f', name, last['n'],
                                last['mode'], last['score'], last['qualified'], last['similarity'])
                    if turn+1 < limit:
                        dispatch(name)
                except (ValueError, RuntimeError, KeyError, OSError, ArithmeticError) as exc:
                    LOGGER.exception('课题 %s 本次停止，其他组继续', name)
                    errors.append(f'{name} {exc}')
            if not pending:
                break
    if errors:
        raise RuntimeError('；'.join(errors))
