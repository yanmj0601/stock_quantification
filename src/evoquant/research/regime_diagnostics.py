"""仅供冻结后评价，按每段状态的首日观察后续路径，不向决策传递未来信息。"""
from collections import defaultdict
from statistics import fmean, median
from collections.abc import Iterator

import numpy as np

from evoquant.research.regimes import DOWN, RANGE, TURN, UP

NAMES = {UP: '上行', DOWN: '下行', TURN: '反转', RANGE: '震荡'}


def evaluation_windows(x: dict) -> Iterator[tuple[int, np.ndarray]]:
    """有效区间单独统计，后验窗口不能跨越缺失日。"""
    for j in range(len(x['symbols'])):
        if 'spans' in x:
            for start, stop in x['spans'][j]:
                yield j, np.arange(start, stop)
        else:
            yield j, np.flatnonzero(x['live'][:, j])


def describe(x: dict, group: dict, key: str) -> dict:
    """剔除预热期和缺线日。长度统计排除尾部未结束片段。"""
    lengths, outcomes, hits = defaultdict(list), defaultdict(list), defaultdict(list)
    repaired, sample = [], []
    total = known = switches = adjacent = 0
    for j, ix in evaluation_windows(x):
        symbol = x['symbols'][j]
        s = x['signals'][key][ix, j]
        c = x['close'][ix, j]
        bars = [group[symbol][x['days'][i]] for i in ix]
        if len(c) <= 20:
            continue
        total += len(c) - 20
        known += int(np.count_nonzero(s[20:]))
        adjacent += len(c) - 21
        changes = np.flatnonzero(s[21:] != s[20:-1]) + 21
        switches += len(changes)
        if len(c) > 30:
            sample.extend((c[30:] / c[20:-10] - 1).tolist())
        starts = [20, *changes]
        for i, start in enumerate(starts):
            state = s[start]
            if not state:
                continue
            if i + 1 < len(starts):
                lengths[state].append(int(starts[i+1] - start))
            if start + 10 >= len(c):
                continue
            future = c[start+1:start+11]
            move = float(future[-1] / c[start] - 1)
            outcomes[state].append(move)
            if state == RANGE:
                window = bars[start-20:start]
                ok = min(b.low for b in window) <= future.min() and future.max() <= max(b.high for b in window)
            else:
                ok = move < 0 if state == DOWN else move > 0
            hits[state].append(bool(ok))
            if state == TURN:
                next_trend = next((a for a in s[start+1:start+11] if a in (UP, DOWN)), None)
                repaired.append(next_trend == UP)
    stats = {}
    for k, name in NAMES.items():
        durations = lengths[k]
        stats[name] = dict(samples=len(outcomes[k]), success=fmean(hits[k]) if hits[k] else None,
                           median_days=median(durations) if durations else None,
                           mean_return=fmean(outcomes[k]) if outcomes[k] else None,
                           median_return=median(outcomes[k]) if outcomes[k] else None)
    runs = [n for sizes in lengths.values() for n in sizes]
    return dict(coverage=known/total if total else None, switches=switches/adjacent if adjacent else None,
                one_day=runs.count(1)/len(runs) if runs else None, states=stats,
                turn_to_up=fmean(repaired) if repaired else None,
                market_positive=fmean(v > 0 for v in sample) if sample else None)
