"""训练批量回放。与逐日回放共用决策和单账户成交逻辑，冻结时逐日对账。"""
from hashlib import sha256
from statistics import fmean

import numpy as np

from evoquant.research.point_quality import measure
from evoquant.research.scoring import score, passive_paths
from evoquant.research.registry import Config, build_strategy
from evoquant.services.robot_quality import diagnose
from evoquant.research.segments import segment_metrics
from evoquant.services.timing_experiment import Account, tradable


def candles_for(days: list, group: dict) -> list:
    return [[[d.isoformat(), b.open, b.high, b.low, b.close] for d in days
             if (b := rows.get(d)) is not None and tradable(b)] for rows in group.values()]


def simulate(x: dict, cfg: Config, fee: float, capital: float) -> tuple[np.ndarray, list]:
    """只遍历有委托的账户，净值按矩阵更新。末根收盘结算不计卖点。"""
    live = x['live']
    n = len(x['symbols'])
    eq = np.full((len(live)+1, n), float(capital))
    cash = eq[0].copy()
    qty, last, signal, weights = (np.zeros(n) for _ in range(4))
    robot = build_strategy(x, cfg)
    marks = [[] for _ in range(n)]

    def trade(j: int, price: float, weight: float, day: str, forced: bool) -> None:
        account = Account(float(cash[j]), float(qty[j]))
        change, cost = account.rebalance(float(price), float(weight), fee)
        cash[j], qty[j] = account.cash, account.quantity
        if abs(change) > 1e-10:
            marks[j].append(dict(session=day, kind='fill', price=float(price), forced=forced,
                                 target_weight=float(weight), fee=cost))

    for i, active in enumerate(live):
        stamp = x['days'][i].isoformat()
        for j in np.flatnonzero(active & (signal != 0)):
            trade(j, x['open'][i, j], weights[j], stamp, False)
        last[active] = x['close'][i, active]
        ending = active & (i == len(live)-1)
        for j in np.flatnonzero(ending & (qty != 0)):
            trade(j, last[j], 0., stamp, True)
        eq[i+1] = cash + qty*last
        if (eq[i+1] <= 0).any() or (cash < -1e-6).any():
            raise ValueError('净值或可用资金越界')
        signal, weights = robot.plan(i, qty * last / eq[i+1])
        signal[ending] = 0
    return eq, marks


def reconcile(block: dict, eq: np.ndarray, marks: list) -> None:
    for i, (symbol, row) in enumerate(block['symbols'].items()):
        same = np.array_equal(row['equity'], eq[:, i])
        events = [{key: point[key] for key in ('session', 'price', 'forced', 'target_weight', 'fee', 'kind')}
                  for point in row['points']]
        if not same or events != marks[i]:
            raise ValueError(f'{symbol} 逐日净值或模拟成交与批量回放不一致')


def evaluate(eq: np.ndarray, marks: list, candles: list, spans: list | None = None,
             comparisons: dict | None = None) -> dict:
    curves = eq / eq[0]
    curve = curves.mean(axis=1)
    net = curves[-1] - 1
    move = np.array([c[-1][4] / c[0][1] - 1 for c in candles])
    if spans is None:
        quality = [diagnose(c, points) for c, points in zip(candles, marks, strict=True)]
    else:
        grouped = [segment_metrics(c, points, intervals)
                   for c, points, intervals in zip(candles, marks, spans, strict=True)]
        move = np.array([g[0] for g in grouped])
        quality = [g[1] for g in grouped]
    excess = net - move
    stats = {}
    for key in ('capture', 'avoidance', 'giveback', 'lag', 'exposure'):
        values = [q[key] for q in quality if q[key] is not None]
        stats[key] = fmean(values) if values else None
    for key, count in [('false_entries', 'entry_samples'), ('missed', 'exit_samples'),
                       ('recaptured', 'reentry_samples')]:
        samples = sum(q[count] for q in quality)
        stats[count] = samples
        stats[key] = sum((q[key] or 0)*q[count] for q in quality)/samples if samples else None
    window = min(126, len(curve)-1)
    rolling = curve[window:] / curve[:-window] - 1
    worst = float(rolling.min())
    drawdown = float(np.max(1 - curve/np.maximum.accumulate(curve)))
    wins = int((excess > 1e-12).sum())
    points = measure(candles, marks, spans, (comparisons or {}).get('fee', 0.))
    ranking = score(curve, net, move, quality, drawdown, worst, comparisons, points)
    return dict(**ranking, mean_strategy_return=float(curve[-1]-1), max_drawdown=drawdown,
                worst_126=worst, mean_excess=float(excess.mean()), median_excess=float(np.median(excess)),
                count=len(net), mean_stock_return=float(move.mean()), outperformed=wins, beat_rate=wins/len(net),
                quality=stats, path_sha256=sha256(eq.tobytes()).hexdigest())
