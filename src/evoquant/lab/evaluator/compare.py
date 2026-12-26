"""冻结规则后重排训练路径。任何分数都不能赋予新资格或触发锁定。"""
from collections import Counter
from itertools import product
import math
from pathlib import Path

from evoquant.research.inputs import digest, fingerprint
from .audit import alignment, audit, dominates
from .design import GROUPS, SCALES, Plan


def _valid(*numbers: object) -> bool:
    return all(isinstance(v, (float, int)) and not isinstance(v, bool) and math.isfinite(v) for v in numbers)


def _features(row: dict, ref: dict) -> dict:
    m, b = row['metrics'], ref['metrics']
    features = {k: m.get(k) for k in SCALES}
    gaps = []
    for fold, other in zip(row['folds'], ref['folds'], strict=True):
        if any(fold[k] != other[k] for k in ('start', 'end')):
            raise ValueError('训练分段日历不同')
        if _valid(fold.get('net_return'), other.get('net_return')):
            gaps.append(fold['net_return'] - other['net_return'])
    if gaps and len(gaps) == len(ref['folds']):
        features['weakest_period'] = min(gaps)
    if _valid(m.get('annual'), m.get('annual_double')):
        features['fee_drag'] = m['annual'] - m['annual_double']
    if _valid(m.get('net_return'), b.get('net_return'), m.get('ex_five_excess')):
        features['concentration'] = m['net_return'] - b['net_return'] - m['ex_five_excess']
    return features


def _total(parts: dict, weights: dict) -> float:
    return math.fsum(parts[k]*weights[k] for k in SCALES)/math.fsum(weights.values())


def _score(row: dict, ref: dict, base: dict, weights: dict) -> dict:
    m = _features(row, ref)
    parts = {k: min(100., max(0., 50+25*(m[k]-base[k])/scale))
             if _valid(m[k], base[k]) else None for k, scale in SCALES.items()}
    missing = [k for k, v in parts.items() if v is None]
    return dict(metrics=m, v2=row['total'], v3=None if missing else _total(parts, weights),
                components=parts, missing=missing)


def _sensitivity(pool: list[dict], weights: dict) -> dict:
    wins = Counter()
    if pool:
        for key in weights:
            for factor in (.8, 1.2):
                altered = {**weights, key: weights[key]*factor}
                best = min(pool, key=lambda r: (-_total(r['components'], altered), r['v2_rank']))
                wins[best['id']] += 1
    return dict(wins)


def _portfolio(row: dict) -> dict:
    m = row['metrics']
    return dict(id=row['id'], study=row['study'], version=row['version'], reasons=row['reasons'],
                data_eligible=row['data_eligible'], double_excess=m['annual_double']-m['spy_annual'],
                **{k: m.get(k) for k in ('annual', 'max_drawdown', 'spy_annual', 'excess', 'up_capture',
                                         'down_capture', 'worst_fold_excess', 'unsettled', 'zero_recovery_return')})


def _joint(pool: list[dict], weights: dict) -> dict:
    # 穷举每项同时上下浮动的所有顶点，只作敏感性诊断，不据此回调权重。
    if not pool:
        return {}
    wins = Counter()
    for factors in product((.8, 1.2), repeat=len(SCALES)):
        w = {k: weights[k]*f for k, f in zip(SCALES, factors, strict=True)}
        best = min(pool, key=lambda r: (-_total(r['components'], w), r['v2_rank']))
        wins[best['id']] += 1
    return dict(wins)


def compare(data: dict, plan: Plan, driver: str) -> dict:
    evidence = audit(data)
    ref = data['baseline']
    base = _features(ref, ref)
    baseline = _score(ref, ref, base, plan.weights)
    if baseline['missing']:
        raise ValueError('对照缺少评分证据')
    rows, portfolio = [], []
    for r in data['candidates']:
        if r['track'] == 'portfolio':
            portfolio.append(_portfolio(r))
            continue
        if r['track'] != 'timing':
            raise ValueError('不支持的研究线')
        result = _score(r, ref, base, plan.weights)
        reasons = list(r['reasons'])
        if result['missing']:
            reasons.append('缺少评分证据 ' + '、'.join(result['missing']))
        rows.append(dict(id=r['id'], study=r['study'], version=r['version'], selected=r['selected'],
                         path_digest=r['path_digest'], fixed=r['research_only'], qualified=r['qualified'],
                         v2_rank=r['rank'], rank=None, reasons=reasons, **result))

    # 原榜单只为每个合格路径分配一个名次，不能用同路径的另一条宽松课题记录绕开原门槛。
    seen, pool = {}, []
    for row in sorted(rows, key=lambda r: (r['v2_rank'] is None, r['fixed'])):
        path = row['path_digest']
        row['same_as'] = seen.get(path)
        seen.setdefault(path, row['id'])
        if (not row['same_as'] and not row['fixed'] and row['qualified']
                and row['v2_rank'] is not None and not row['reasons']):
            pool.append(row)
    pool.sort(key=lambda r: (-r['v3'], r['v2_rank']))
    for i, row in enumerate(pool, 1):
        row['rank'] = i
    leader = next((r for r in rows if r['v2_rank'] == 1), None)
    challengers = [r['id'] for r in pool if leader and not leader['missing']
                   and dominates(r['metrics'], leader['metrics'])]
    code = {p.name: digest(p) for p in Path(__file__).parent.glob('*.py')}
    return dict(schema='lab-evaluation-v3', role='evaluator', driver=driver,
                evaluator=fingerprint(code), source=fingerprint(data), audit=evidence,
                plan=plan.model_dump(), scales=GROUPS, rule_id=fingerprint([plan.weights, GROUPS, code])[:20],
                baseline=baseline, rows=rows, portfolio=portfolio, challengers=challengers,
                sensitivity=_sensitivity(pool, plan.weights), joint_sensitivity=_joint(pool, plan.weights),
                admitted=alignment(pool, 'v3'),
                previous=alignment(pool, 'v2'),
                all_paths=alignment([r for r in rows if not r['fixed'] and not r['same_as']], 'v3'),
                **{k: data[k] for k in ('snapshot', 'inventory', 'start', 'end', 'stocks', 'sessions')})
