"""独立多头账户。持有期间股数不变，连续相同目标不会产生隐式调仓。"""
from dataclasses import dataclass

import numpy as np
import pandas as pd

from evoquant.services.timing_experiment import Account
from .data import Panel

ACTIONS = {'建仓': 'entry', '加仓': 'add', '减仓': 'reduce', '清仓': 'exit'}


@dataclass
class Replay:
    equity: np.ndarray
    exposure: np.ndarray
    fills: list[list[dict]]
    cancelled: int
    cost: float
    turnover: float
    rate: float
    signals: pd.DataFrame


def simulate(panel: Panel, targets: pd.DataFrame, fee: float, *, reason: str = '目标仓位变化',
             stop: float | None = None, sparse: bool = False) -> Replay:
    opening, close = panel.open.values, panel.close.values
    values = targets.to_numpy(dtype=float)
    if (not targets.index.equals(panel.close.index) or not targets.columns.equals(panel.close.columns)
            or not 0 <= fee < 1 or (values < 0).any() or (values > 1).any()):
        raise ValueError('非法日期、列、费率或仓位')
    n = len(panel.close.columns)
    live = np.isfinite(close) & (panel.volume.values > 0)
    equity, exposure, signals = (np.full(close.shape, np.nan) for _ in range(3))
    last, quantity, basis, intended = (np.zeros(n) for _ in range(4))
    cash = np.ones(n)
    fills = [[] for _ in range(n)]
    days = panel.close.index
    cancelled = 0
    cost = turnover = 0.
    pending = np.full(n, np.nan)
    protected = np.zeros(n, bool)
    for i, active in enumerate(live):
        ordered = np.isfinite(pending)
        cancelled += int(np.sum(ordered & ~active))
        for j in np.flatnonzero(ordered & active):
            price = float(opening[i, j])
            target = float(pending[j])
            account = Account(float(cash[j]), float(quantity[j]))
            amount = account.value(price)
            delta, charge = account.rebalance(price, target, fee)
            intended[j] = target
            if abs(delta * price) < 1e-12:
                continue
            if not quantity[j]:
                basis[j] = price
            action = ('建仓' if not quantity[j] else '清仓' if not target else
                      '加仓' if delta > 0 else '减仓')
            fills[j].append(dict(session=days[i], signal_date=days[i-1], action=action,
                                 price=price, weight=target, fee=charge,
                                 reason='硬止损' if protected[j] else reason))
            cash[j], quantity[j] = account.cash, account.quantity
            cost += charge
            turnover += abs(delta) * price / amount
        last[active] = close[i, active]
        equity[i] = cash + quantity * last
        exposure[i] = quantity * last / equity[i]
        decision = np.where(active, values[i], np.nan)
        protected = ((quantity > 0) & active & (last <= basis * (1 - stop))
                     if stop is not None else np.zeros(n, bool))
        decision[protected] = 0
        pending = np.where(sparse | (decision != intended), decision, np.nan)
        signals[i] = np.where(active, np.where(np.isfinite(decision), decision, intended), np.nan)
    if (cash < -1e-8).any() or (equity <= 0).any() or not np.isfinite(equity).all():
        raise ValueError('账户越界')
    return Replay(equity, exposure, fills, cancelled, cost/n, turnover/n, fee,
                  pd.DataFrame(signals, index=days, columns=panel.close.columns))


def folds(days: pd.Index) -> list[tuple[int, int]]:
    return [(int(x[0]), int(x[-1]) + 1) for x in np.array_split(np.arange(len(days)), 3) if len(x)]


def _points(panel: Panel, replay: Replay) -> dict:
    days = panel.close.index
    boundaries = {i: end for start, end in folds(days) for i in range(start, end)}
    observations = {k: [] for k in ACTIONS.values()}
    for j, rows in enumerate(replay.fills):
        for trade in rows:
            i = days.get_loc(trade['session'])
            observations[ACTIONS[trade['action']]].append((i, j, boundaries[i]))
    results = {}
    for key, rows in observations.items():
        results[key + '_count'] = len(rows)
        sign = 1 if key in ('entry', 'add') else -1
        for n in (1, 3, 5, 10):
            i, j, end = np.asarray(rows, dtype=int).reshape(-1, 3).T
            i, j = i[i+n <= end], j[i+n <= end]
            complete = np.isfinite(panel.close.values[i[:, None]+np.arange(n), j[:, None]]).all(axis=1)
            i, j = i[complete], j[complete]
            results[f'{key}_samples_{n}'] = len(i)
            if not len(i):
                continue
            price = panel.open.values[i, j]
            move = panel.close.values[i+n-1, j] / price - 1
            edge = sign * move - replay.rate * (2 + move)
            results[f'{key}_edge_{n}'] = float(edge.mean())
            results[f'{key}_hit_{n}'] = float((edge > 0).mean())
            if n == 5:
                lows = panel.low.values[i[:, None] + np.arange(5), j[:, None]].min(axis=1)
                results[key + '_errors'] = int(((lows <= .97 * price) if sign == 1 else (move >= .03)).sum())
    return results


def diagnostics(panel: Panel, replay: Replay) -> dict:
    days, symbols = panel.close.index, panel.close.columns
    mean = replay.equity.mean(axis=1)
    growth = np.r_[1., mean]
    draw = 1 - growth / np.maximum.accumulate(growth)
    close = panel.close.ffill().values
    first = panel.open.bfill().iloc[0].values
    passive = np.where(np.isfinite(close), close / first / (1 + replay.rate), 1.)
    bench = np.r_[1., passive.mean(axis=1)]
    blocks = []
    for start, end in folds(days):
        gain = growth[end] / growth[start] - 1
        base = bench[end] / bench[start] - 1
        blocks.append(dict(start=days[start], end=days[end-1], net_return=gain, hold=base,
                           excess=gain-base))
    detail = _points(panel, replay)
    move = np.diff(bench) / bench[:-1]
    daily = np.diff(growth) / growth[:-1]

    def capture(sel: np.ndarray) -> float:
        return float(daily[sel].sum() / move[sel].sum()) if sel.any() else 0.

    metrics = dict(net_return=mean[-1]-1, annual=mean[-1] ** (252/len(days))-1,
                   max_drawdown=draw.max(), exposure=replay.exposure.mean(), cost=replay.cost,
                   turnover=replay.turnover, median_return=np.median(replay.equity[-1])-1,
                   beat_hold=(replay.equity[-1] > passive[-1]).mean(), hold=bench[-1]-1,
                   upside_capture=capture(move > 0), downside_avoidance=1-capture(move < 0),
                   worst_fold_excess=min(b['excess'] for b in blocks),
                   winning_folds=sum(1 for b in blocks if b['excess'] > 0),
                   entries=detail['entry_count'], additions=detail['add_count'],
                   exits=detail['exit_count'], reductions=detail['reduce_count'],
                   active_days=len({r['session'] for rows in replay.fills for r in rows}),
                   cancelled=replay.cancelled, traded_symbols=sum(bool(x) for x in replay.fills))
    for name, key in (('missed_rate', 'exit'), ('false_entry_rate', 'entry')):
        if count := detail[key + '_samples_5']:
            metrics[name] = detail[key + '_errors'] / count
    curve = [dict(session=d, equity=m, drawdown=dist, exposure=w, spy=spy)
             for d, m, dist, w, spy in zip(days, mean, draw[1:], replay.exposure.mean(axis=1),
                                            panel.spy / panel.spy.iloc[0])]
    return dict(metrics=metrics, breakdown=detail, curve=curve, symbols=list(symbols), folds=blocks)
