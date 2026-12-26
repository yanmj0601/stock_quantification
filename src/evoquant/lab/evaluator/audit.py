"""复核计分的方向、重复性和排序冲突。只向规则设计者提供训练汇总。"""
from itertools import combinations
import math

import pandas as pd

from ..evaluation_v2.rules import RULES, judge

DIRECTIONS = dict(annual=1, upside_capture=1, max_drawdown=-1, median_dd=-1)


def dominates(a: dict, b: dict) -> bool:
    """四项优先目标的改进，不代表所有交易能力均优。"""
    gaps = [(a[k]-b[k])*side for k, side in DIRECTIONS.items()]
    return min(gaps) >= 0 and max(gaps) > 0


def alignment(rows: list[dict], field: str) -> dict:
    scored = [r for r in rows if r[field] is not None and
              all(r['metrics'].get(k) is not None for k in DIRECTIONS)]
    frame = pd.DataFrame([dict(points=r[field], **{k: r['metrics'][k] for k in DIRECTIONS})
                          for r in scored], columns=['points', *DIRECTIONS])
    corr = frame.rank().corr()['points']
    conflicts = pairs = 0
    for a, b in combinations(scored, 2):
        if dominates(b['metrics'], a['metrics']):
            a, b = b, a
        if dominates(a['metrics'], b['metrics']):
            pairs += 1
            conflicts += int(a[field] < b[field])
    return dict(count=len(scored), comparable=pairs, conflicts=conflicts,
                spearman={k: round(corr[k], 4) if math.isfinite(corr[k]) else None
                          for k in DIRECTIONS})


def _probes(b: dict) -> dict:
    # 一次仅改变一个假设条件，隔离硬门槛与打分行为。模拟输入不作为真实候选。
    m = dict(b, annual=b['annual']+.005, relative_wins=3, stock_wins=b['stocks'],
             entries=30, exits=30, active_days=30, exposure=.5)
    cases = {'control': {}, 'cash': dict(exposure=0.), 'no_exits': dict(exits=0),
             'turnover': dict(turnover=2*b['turnover']), 'concentrated': dict(stock_wins=1),
             'missing_trend': dict(trend_net_20=None), 'missing_capture': dict(upside_capture=None)}
    return {k: judge({**m, **changes}, b)['qualified'] for k, changes in cases.items()}


def audit(data: dict) -> dict:
    if data['schema'] != 'lab-evaluation-v2' or data['rules'] != RULES:
        raise ValueError('需要当前 V2 训练重评档案')
    b = data['baseline']['metrics']
    timing = [r for r in data['candidates'] if r['track'] == 'timing']
    # 同一路径可能跨课题，先保留具备原资格的代表。固定对照不参与统计。
    paths = {}
    for r in sorted(timing, key=lambda r: r['rank'] is None):
        if not r['research_only']:
            paths.setdefault(r['path_digest'], r)
    rows = list(paths.values())
    eligible = [r for r in rows if r['rank'] is not None]
    direct = {k: group['weight']/len(group['scales'])
              for group in RULES.values() for k in group['scales']}
    direct.setdefault('upside_capture', 0.)
    keys = list(RULES['趋势持有']['scales'])
    frame = pd.DataFrame([r['metrics'] for r in rows], columns=keys)
    corr = frame.rank().corr(min_periods=3)
    trend = {f'{a}/{z}': round(corr.loc[a, z], 4) for a, z in combinations(keys, 2)
             if math.isfinite(corr.loc[a, z])}
    return dict(timing=len(timing), fixed=sum(r['research_only'] for r in timing),
                unique=len(rows), qualified=len(eligible), direct=direct, trend_spearman=trend,
                trend_headroom={k: 1-b[k] for k in keys}, probes=_probes(b),
                all_paths=alignment(rows, 'total'), admitted=alignment(eligible, 'total'),
                clipped={k: sum(r['components'][k] in (0, 100) for r in rows)
                         for k in direct if k in data['baseline']['components']})
