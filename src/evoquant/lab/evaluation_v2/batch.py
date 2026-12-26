"""核对课题、归档和行情，按原始成交重建账户。完全独立于训练、审批和发布。"""
from hashlib import sha256
import json
import logging
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import pandas as pd

from evoquant.research.inputs import digest, fingerprint
from .. import timing
from ..artifacts import read_round
from ..control import Journal, key
from ..data import Panel, snapshot
from ..portfolio.metrics import measure
from ..runner import Engine, FEE, protocol, qualify
from .measures import Market, analyze
from .rules import RULES, judge, score

LOGGER = logging.getLogger(__name__)


def verified_report(log: Journal, s: dict, row: dict, identity: str) -> dict:
    doc = read_round(log, s['id'], row['version'])
    if s['snapshot'] != identity or doc['snapshot'] != identity:
        raise ValueError('课题、报告和当前输入快照不一致')
    if doc['version'] != row['version'] or doc['engine'] != s['protocol']:
        raise ValueError('版本或归档引擎与课题不一致')
    if any(doc[k] != row[k] for k in ('baseline', 'metrics')):
        raise ValueError('课题摘要与冻结报告不一致')
    return doc


def _verify(actual: dict, recorded: dict) -> None:
    for k, value in actual.items():
        if k not in recorded or (value != recorded[k] and (
                value is None or recorded[k] is None
                or not np.isclose(value, recorded[k], rtol=1e-10, atol=1e-12))):
            raise ValueError(f'复算指标不一致 {k}')


def reconstruct(p: Panel, folder: Path, doc: dict) -> timing.Replay:
    """只重播实际成交，档案里的因果公式、昨日信号和事后标签均不求值。"""
    if doc['symbols'] != list(p.close.columns):
        raise ValueError('训练股票或顺序不一致')
    days = list(p.close.index)
    if [r['session'] for r in doc['curve']] != days:
        raise ValueError('训练日历不一致')
    path = folder / 'stocks.zip'
    if digest(path) != json.loads((folder / 'hashes.json').read_bytes())[path.name]:
        raise ValueError('逐股归档校验失败')
    which = {d: i for i, d in enumerate(days)}
    targets = np.full(p.close.shape, np.nan)
    account = np.empty((*p.close.shape, 2))
    records = []
    with ZipFile(path) as z:
        for j in range(len(p.close.columns)):
            a = np.frombuffer(z.read(f'{j}.bin'), dtype='<f8').reshape(-1, 3)
            if not np.array_equal(a[:, 2], p.close.values[:, j], equal_nan=True):
                raise ValueError('逐股收盘价、日期或缺口不符')
            account[:, j] = a[:, :2]
            rows = json.loads(z.read(f'{j}.json'))
            prior = 0
            for fill in rows:
                i = which[fill['session']]
                if i <= prior or days[i-1] != fill['signal_date']:
                    raise ValueError('成交日序或信号日期异常')
                targets[i-1, j] = fill['weight']
                prior = i
            records.append(rows)
    signals = pd.DataFrame(targets, index=p.close.index, columns=p.close.columns)
    r = timing.simulate(p, signals, FEE, sparse=True)
    if not (np.allclose(r.equity, account[:, :, 0], rtol=1e-10, atol=1e-12) and
            np.allclose(r.exposure, account[:, :, 1], rtol=1e-10, atol=1e-12)):
        raise ValueError('逐日净值或仓位复算不一致')
    for before, after in zip(records, r.fills, strict=True):
        for a, b in zip(before, after, strict=True):
            if any(a[k] != b[k] for k in ('action', 'price', 'fee', 'session', 'weight')):
                raise ValueError('成交、价格或费用复算不一致')
    # 归档没有撤单意图，不能从已成交指令反推撤单次数。
    r.cancelled = doc['metrics']['cancelled']
    return r


def _profile(m: Market, r: timing.Replay, ref: timing.Replay, base: dict, stress: dict) -> dict:
    d = timing.diagnostics(m.p, r)
    wins = sum(a['net_return'] > b['net_return'] for a, b in zip(d['folds'], base['folds'], strict=True))
    profile = analyze(m, r, ref)
    metrics = dict(**d['metrics'], **profile['metrics'], relative_wins=int(wins),
                   price_missed=d['breakdown'].get('exit_errors'),
                   price_sample=d['breakdown']['exit_samples_5'])
    for k in ('zero', 'double'):
        metrics[f'annual_{k}'] = float((1 + stress[k]) ** (252 / len(r.equity)) - 1)
    path = sha256(r.equity.astype('<f8', copy=False).tobytes())
    path.update(r.exposure.astype('<f8', copy=False).tobytes())
    profile.update(metrics=metrics, folds=d['folds'], path_digest=path.hexdigest())
    return profile


def _portfolio(p: Panel, s: dict, doc: dict) -> dict:
    cfg, curve = doc['config'], doc['curve']
    days = [r['session'] for r in curve]
    if days != list(p.close.index[-len(days):]) or len(days) >= len(p.close):
        raise ValueError('组合日历不一致')
    spy = p.spy.values[-len(days)-1:]
    spy = spy / spy[0] * cfg['initial_cash']
    if not np.allclose(spy[1:], [r['spy'] for r in curve], rtol=1e-10, atol=1e-9):
        raise ValueError('组合基准不一致')
    nav = np.array([cfg['initial_cash']] + [r['equity'] for r in curve])
    fresh, folds = measure(nav, spy, days, cfg['folds'])
    for k in ('cost', 'turnover', 'exposure'):
        del fresh[k]
    _verify(fresh, doc['metrics'])
    metrics = dict(doc['metrics'], **fresh, spy_annual=fresh['annual']-fresh['excess'],
                   annual_double=doc['stress']['double']['annual'],
                   annual_zero=doc['stress']['zero']['annual'])
    eligible = (doc['eligible'] and doc['sector_mode'] == 'historical' and p.members is not None
                and p.sectors is not None and not metrics['unsettled'] and not doc['risk']['unknown_days'])
    reasons = qualify('portfolio', metrics, doc['baseline'], eligible,
                      limit=s['max_drawdown'], improvement=s['min_improvement'])
    return dict(metrics=metrics, folds=folds, limitations=doc['limitations'], qualified=not reasons,
                reasons=reasons, sector_mode=doc['sector_mode'], attribution=doc['attribution'],
                baseline_annual=doc['baseline']['annual'], data_eligible=eligible)


def rank(rows: list[dict]) -> None:
    """先看准入，只对不同的合格单股路径排位，固定实验也保留完整档案。"""
    seen, n = {}, 0
    for r in rows:
        r['rank'] = None
    singles = [r for r in rows if r['track'] == 'timing']
    for r in sorted(singles, key=lambda x: (not x['qualified'], -(x['total'] or 0),
                                           -(x['dimensions']['风险控制'] or 0))):
        path = r['path_digest']
        r['same_as'] = seen.get(path)
        if path not in seen:
            seen[path] = r['id']
            if r['qualified']:
                n += 1
                r['rank'] = n


def _inventory(log: Journal) -> list[dict]:
    states = []
    for item in sorted(log.list(), key=lambda x: x['id']):
        s = log.raw(item['id'])
        if s['rounds']:
            states.append({k: s.get(k) for k in ('evaluation', 'id', 'track', 'slot', 'snapshot', 'protocol', 'rounds',
                                             'selected', 'max_drawdown', 'min_improvement')})
    if not states:
        raise ValueError('找不到已完成的训练版本')
    return states


def reference_account(engine: Engine, m: Market) -> tuple[timing.Replay, dict, dict]:
    """离线重评与研究课题共用同一套基线成交及压力测试。"""
    r = timing.simulate(m.p, engine.signals, FEE, sparse=True)
    base = timing.diagnostics(m.p, r)
    stress = {name: float(timing.simulate(m.p, engine.signals, rate, sparse=True).equity[-1].mean()-1)
              for name, rate in (('zero', 0.), ('double', FEE*2))}
    reference = _profile(m, r, r, base, stress)
    reference.update(score(reference['metrics'], reference['metrics']))
    return r, base, reference


def evaluate(engine: Engine, log: Journal) -> dict:
    from .study import protocol_for

    states = _inventory(log)
    identity, current = engine.identity, protocol()
    code = fingerprint({x.name: digest(x) for x in Path(__file__).parent.glob('*.py')})
    m = Market(engine.panel)
    LOGGER.info('重建 States 87 训练账户，共 %d 个课题', len(states))
    r, base, reference = reference_account(engine, m)
    bm = reference['metrics']
    rows = []
    for s in states:
        for n, row in enumerate(s['rounds'], 1):
            name, v = s['id'], row['version']
            LOGGER.info('核对并重评 %s R%d %s', name, n, v)
            doc = verified_report(log, s, row, identity)
            if s['track'] == 'timing':
                _verify(base['metrics'], doc['baseline'])
                account = reconstruct(m.p, log.folder(name)/key(v), doc)
                result = _profile(m, account, r, base, doc['stress'])
                _verify(doc['metrics'], result['metrics'])
                _verify(dict(price_missed=doc['breakdown'].get('exit_errors')), result['metrics'])
                overrides = {k: s[k] for k in ('max_drawdown', 'min_improvement')} if s['evaluation'] == 'v2' else {}
                result.update(judge(result['metrics'], bm, research_only=doc.get('research_only', False), **overrides))
                if s['evaluation'] == 'v2' and s['protocol'] == protocol_for(s):
                    if fingerprint(result) != fingerprint(doc['evaluation_v2']):
                        raise ValueError('归档和离线重评的 V2 能力档案不一致')
                del account
            elif s['track'] == 'portfolio':
                result = _portfolio(m.p, s, doc)
            else:
                raise ValueError('未知研究类型')
            result.update(id=f'{name}/R{n}', study=name, version=v, track=s['track'],
                          hypothesis=row['hypothesis'], artifact=row['artifact'],
                          archived_protocol=s['protocol'], current_protocol=s['protocol'] == protocol_for(s),
                          research_only=doc.get('research_only', False), old_qualified=row['qualified'],
                          old_reasons=row['reasons'], selected=s['selected'] == v)
            rows.append(result)
            del doc
    if (states != _inventory(log) or snapshot(engine.root, engine.history) != identity
            or protocol() != current):
        raise RuntimeError('复算期间训练清单、快照或协议变化，停止出榜')
    rank(rows)
    return dict(schema='lab-evaluation-v2', snapshot=identity, protocol=current, evaluator=code,
                inventory=fingerprint(states), rules=RULES, fee=FEE, sessions=len(m.days),
                start=m.p.close.index[0], end=m.p.close.index[-1], stocks=len(m.p.close.columns),
                baseline=reference, candidates=rows)
