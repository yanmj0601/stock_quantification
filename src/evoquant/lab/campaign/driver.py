"""一个执行器串行接续自适应 C 组。预算按北京时间自然日和实际登记的课题计算。"""
import logging
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from typing import Callable

from evoquant.research.inputs import digest, fingerprint, save
from ..agents import DRIVER, _invoke
from ..artifacts import read_round
from ..control import Journal, Proposal, event, lock
from ..evaluation_v2.study import V2Engine, V2Ticket, protocol_for
from ..exploration.driver import propose
from ..exploration.study import GuardedJournal, _syntax, observation, sync
from ..formula import calculate
from .lead import Plan, decide, review
from .store import Store, message

LOGGER = logging.getLogger(__name__)


class Changed(RuntimeError):
    """人工操作或换日后不得提交旧分派。"""


def signature() -> str:
    here = Path(__file__).parent
    return fingerprint([DRIVER, {p.parent.name + '/' + p.name: digest(p)
                                 for folder in (here, here.parent / 'exploration')
                                 for p in folder.glob('*.py')}])


def seed_for(log: Journal, engine: V2Engine, source: str, version: str) -> tuple[dict, dict, object]:
    s = log.raw(source)
    if (s['status'] != 'locked' or s['selected'] != version or s['slot'] != 'model'
            or s.get('evaluation') != 'v2' or s['track'] != 'timing'
            or s['snapshot'] != engine.identity or s['protocol'] != protocol_for(s)):
        raise RuntimeError('必须使用同一窗口、同一协议下已锁定的 V2 单股模型')
    row = next((r for r in s['rounds'] if r['version'] == version and r['qualified']), None)
    if not row:
        raise RuntimeError('锁定训练版本未通过准入')
    seed, bits = observation(log, s, row, 0)
    if not seed['qualified'] or row['rank'] != [seed['score'], seed['risk']]:
        raise RuntimeError('锁定版本与训练归档不符')
    return s, seed, bits


def check_current(store: Store, expected: dict) -> None:
    current = store.read()
    if (current['status'] != 'active' or current['revision'] != expected['revision']
            or current['day'] != store.today()):
        raise Changed('计划状态、日期或引导发生变化')


class ChargedJournal(Journal):
    """人工控制与实际扣轮次使用相同锁顺序。模型推理和回放不持有计划锁。"""
    def __init__(self, guarded: GuardedJournal, store: Store, state: dict):
        super().__init__(guarded.root)
        self.guarded, self.store, self.state = guarded, store, state

    def start(self, name: str, proposal: Proposal) -> str:
        with lock(self.store.folder / 'change.lock'):
            check_current(self.store, self.state)
            return self.guarded.start(name, proposal)


class Campaign(Store):
    def _init(self, plan: Plan, engine: V2Engine) -> None:
        source, _, _ = seed_for(self.log, engine, plan.source, plan.version)
        state = dict(plan=plan.model_dump(), source=plan.source, version=plan.version,
                     protocol=source['protocol'], snapshot=engine.identity, driver=signature(),
                     revision=0, day=self.today(), slots={}, tested=[], batches=[], guidance=[], controls=[],
                     status='active', stalled=0)
        message(state, '持续研究已登记')
        save(self.path, state)

    def _reserve(self, plan: Plan) -> dict:
        with self.edit() as s:
            day = self.today()
            if day < s['day']:
                raise RuntimeError('本机日期倒退')
            if s['status'] != 'active':
                raise Changed('持续研究暂停或终止')
            if s['day'] != day:
                s.update(day=day, slots={})
            child = self.current(s)
            if child:
                s['slots'].setdefault(child['id'], child['used'])
            if len(s['slots']) > plan.daily_batches:
                raise RuntimeError('批次配额超限')
        return s

    @staticmethod
    def _ticket(plan: Plan, source: dict, batch: dict, number: int) -> V2Ticket:
        return V2Ticket(id=batch['id'], title=f"持续研究 · 第 {number} 批 · {batch['focus']}",
                        objective=f"{plan.objective} 本批重点为{batch['focus']}。{batch['instruction']}",
                        track='timing', evaluation='v2', slot='model', budget=plan.batch_size,
                        patience=plan.batch_size, **{k: source[k] for k in
                                                    ('max_drawdown', 'min_improvement', 'hard_stop')})

    def _folds(self, name: str, version: str) -> list[float]:
        profile = read_round(self.log, name, version)['evaluation_v2']
        return [f['net_return'] for f in profile['folds']]

    def _open(self, s: dict, plan: Plan, source: dict, seed: dict,
              model: Callable) -> str:
        def request(prompt: str, payload: str) -> str:
            check_current(self, s)
            return model(prompt, payload)

        direction, calls = decide(s, seed, self._folds(s['source'], s['version']), request)
        number = len(s['batches']) + 1
        name = f'{plan.id}-b{number:04d}-c'
        ticket = self._ticket(plan, source, dict(id=name, **direction.model_dump()), number)
        token = fingerprint([s['driver'], s['plan'], ticket.model_dump(), seed])
        with self.edit() as current:
            check_current(self, s)
            if len(current['slots']) >= plan.daily_batches:
                raise Changed('已达到当日批次上限')
            if self.log.folder(name).exists():
                raise RuntimeError('新课题编号已存在，禁止覆盖')
            changed = bool(number > 1 and s['batches'][-1]['focus'] != direction.focus)
            batch = dict(id=name, source=s['source'], version=s['version'], used=0,
                         changed=changed, status='active', lead_calls=calls, experiment=token, **direction.model_dump())
            current['batches'].append(batch)
            current['slots'][name] = 0
            message(current, ('研究方向调整为' if changed else '本批研究') + direction.focus)
            LOGGER.info('%s 第 %d 批 · %s · %s', plan.id, number, direction.focus, direction.reason)
        return name

    def _register(self, plan: Plan, engine: V2Engine, source: dict, seed: dict) -> None:
        with self.edit() as s:
            batch = s['batches'][-1]
            if s['status'] != 'active':
                raise Changed('计划已暂停')
            if s['day'] != self.today():
                raise Changed('日期发生变化')
            s['slots'].setdefault(batch['id'], 0)
            if self.current(s) is None:
                name = batch['id']
                ticket = self._ticket(plan, source, batch, len(s['batches']))
                # 先准备完整课题再对工作台可见。中断后复用已冻结方向，不重复请求负责人。
                with TemporaryDirectory(dir=self.folder) as temp:
                    journal = Journal(Path(temp))
                    engine.register(journal, ticket)
                    with journal.edit(name) as child:
                        child['campaign'] = plan.id
                        child['exploration'] = dict(group='C', experiment=batch['experiment'],
                                                    source=s['source'], seed=seed, nodes=[], calls=[],
                                                    dispatch={}, elites=[0])
                        event(child, 'lead', 'summary', f"研究负责人 · {batch['reason']}。{batch['instruction']}")
                        for note in s['guidance'][-5:]:
                            event(child, 'human', 'guide', note)
                    journal.folder(name).rename(self.log.folder(name))
            batch['registered'] = True

    def _close(self, name: str, child: dict) -> None:
        result = review(child)
        if result['winner']:
            x = child['exploration']
            base = self._folds(x['source'], x['seed']['version'])
            actual = self._folds(name, child['selected'])
            result['fold_delta'] = [a - b for a, b in zip(actual, base, strict=True)]
        with self.edit() as s:
            if s['status'] == 'cancelled':
                return
            batch = s['batches'][-1]
            batch.update(result, status=child['status'])
            s['tested'].extend(fingerprint(_syntax(row['changes'])) for row in child['rounds'])
            if result['advanced']:
                s.update(source=name, version=child['selected'], stalled=0)
            else:
                s['stalled'] += 1
            maximum = s['plan']['max_batches']
            if maximum and len(s['batches']) >= maximum:
                s['status'] = 'completed'
            message(s, f"第 {len(s['batches'])} 批完成，{result['passed']} 轮合格。{result['summary']}")

    def _batch(self, plan: Plan, engine: V2Engine, model: Callable, remaining: int) -> int:
        s = self._reserve(plan)
        source, seed, bits = seed_for(self.log, engine, s['source'], s['version'])
        if source['protocol'] != s['protocol'] or engine.identity != s['snapshot']:
            raise RuntimeError('计划与训练起点的快照或协议不一致')
        if not s['batches'] or 'completed' in s['batches'][-1]:
            name = self._open(s, plan, source, seed, model)
        else:
            name = s['batches'][-1]['id']
        self._register(plan, engine, source, seed)
        s = self.read()
        batch = s['batches'][-1]
        cache = [bits]
        tested = set(s['tested'])
        ticket = self._ticket(plan, source, batch, len(s['batches'])).model_dump()

        def check(formula: str) -> None:
            if fingerprint(_syntax(formula)) in tested:
                raise ValueError('同计划前批已回测该公式，请换一种机制')
            values = calculate(engine.panel, formula)
            if (values < 0).any().any() or (values > 1).any().any():
                raise ValueError('仓位必须在 0 到 1 之间')

        def request(prompt: str, payload: str) -> str:
            check_current(self, s)
            return model(prompt, payload)

        with lock(self.log.folder(name) / 'runner.lock', block=False):
            child = self.log.raw(name)
            x = child['exploration']
            if (child['protocol'] != s['protocol'] or child['snapshot'] != s['snapshot']
                    or any(child[k] != v for k, v in ticket.items()) or x['seed'] != seed
                    or fingerprint([s['driver'], s['plan'], ticket, seed]) != batch['experiment']
                    or x['experiment'] != batch['experiment'] or x['group'] != 'C'):
                raise RuntimeError('批次与计划的协议、起点或预算不一致')
            check_current(self, s)
            if child['inflight']:
                self.log.recover(name)
            used = 0
            while True:
                sync(self.log, name, cache)
                child = self.log.raw(name)
                if child['status'] in ('locked', 'no_candidate'):
                    self._close(name, child)
                    return used
                if child['status'] != 'active' or used == remaining:
                    return used
                check_current(self, s)
                self._space(plan)
                idea, guarded = propose(self.log, name, request, check)
                engine.execute(ChargedJournal(guarded, self, s), name, idea)
                used += 1
                LOGGER.info('%s 已执行第 %d 轮', name, child['used'] + 1)

    def _space(self, plan: Plan) -> None:
        if shutil.disk_usage(self.folder).free < plan.reserve_gib * 1024**3:
            raise RuntimeError('可用磁盘低于计划保留空间，暂停研究')

    def run(self, plan: Plan, engine: V2Engine, model: Callable = _invoke,
            limit: int | None = None) -> None:
        if limit is not None and limit < 1:
            raise ValueError('轮次上限必须为正整数')
        with lock(self.folder / 'runner.lock', block=False):
            if not self.ready(plan):
                return
            if not self.path.exists():
                self._init(plan, engine)
            remaining = limit or plan.daily_batches * plan.batch_size
            while remaining and self.ready(plan):
                revision = self.read()['revision']
                try:
                    self._space(plan)
                    if self.read()['driver'] != signature():
                        raise RuntimeError('持续研究代码已变化，需另建计划')
                    remaining -= self._batch(plan, engine, model, remaining)
                except Changed:
                    return
                except (ValueError, KeyError, RuntimeError, OSError, ArithmeticError, TypeError) as exc:
                    with self.edit() as state:
                        if revision != state['revision'] or state['status'] != 'active':
                            return
                        state['status'] = 'paused'
                        why = '磁盘空间不足' if '可用磁盘' in str(exc) else type(exc).__name__
                        message(state, f'执行器暂停 · {why}，请查看本机日志后恢复')
                    raise
