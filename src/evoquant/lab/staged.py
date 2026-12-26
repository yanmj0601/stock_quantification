"""止损成交后逐级恢复仓位。信号只用已收盘的连续行情，分组统计只读已完成的回放。"""
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .data import Panel
from .formula import calculate
from .recovery import BANDS, RAW
from .timing import Replay, folds


@dataclass(frozen=True)
class Plan:
    probe: float
    confirm: bool

    def __post_init__(self) -> None:
        if self.probe not in (.25, .5) or type(self.confirm) is not bool:
            raise ValueError('首笔只比较四分之一与半仓，确认条件必须为布尔值')


@dataclass(frozen=True)
class Signals:
    raw: pd.DataFrame
    band: pd.DataFrame
    fast: pd.DataFrame
    medium: pd.DataFrame


def signals(panel: Panel) -> Signals:
    return Signals(*(calculate(panel, expr) for expr in (
        RAW, BANDS, 'close > mean(close,5)', 'min(close,2) > mean(close,20)')))


def orders(panel: Panel, inputs: Signals, plan: Plan, stop: float) -> pd.DataFrame:
    """正常持仓沿用 C 组。只有清仓、试仓、加仓确实成交后才切换阶段。"""
    if not 0 < stop < 1:
        raise ValueError('止损比例越界')
    for data in vars(inputs).values():
        if not data.index.equals(panel.close.index) or not data.columns.equals(panel.close.columns):
            raise ValueError('仓位信号和行情未对齐')
    close = panel.close.values
    live = np.isfinite(close) & (panel.volume.values > 0)
    targets = np.full(close.shape, np.nan)
    basis = np.zeros(close.shape[1])
    # 正常持仓及首次入场标为 -1，恢复期间只保存已成交的目标比例。
    stage = np.full_like(basis, -1.)
    for i, active in enumerate(live):
        if i:
            prev = targets[i-1]
            opened = active & (prev > 0) & (basis == 0)
            exited = active & (prev == 0) & (basis > 0)
            basis[opened] = panel.open.values[i, opened]
            basis[exited] = 0
            advancing = active & (stage >= 0) & (prev > 0)
            stage[advancing] = prev[advancing]
            stage[stage == 1] = -1
            stage[exited] = 0

        raw, band = inputs.raw.values[i], inputs.band.values[i]
        ready = active & np.isfinite(raw)
        row = targets[i]
        normal = ready & (stage < 0)
        first = normal & (basis == 0)
        row[first] = raw[first]
        adjust = normal & ~first & (band != .8)
        row[adjust] = band[adjust]
        start = ready & (stage == 0)
        if plan.confirm:
            start &= inputs.fast.values[i] == 1
        row[start] = plan.probe
        row[ready & (stage == .25) & (inputs.medium.values[i] == 1)] = .5
        row[ready & (stage == .5) & (band == 1)] = 1.
        # 撤单后重算止损。指标尚未重新预热时也不能取消风险保护。
        row[active & (basis > 0) & (close[i] <= basis * (1 - stop))] = 0.
    return pd.DataFrame(targets, index=panel.close.index, columns=panel.close.columns)


def episodes(result: Replay, panel: Panel) -> dict:
    """从每次清仓算到首次恢复满仓、再次清仓或样本截止，三种结局分别披露。"""
    numbers = {d: i for i, d in enumerate(panel.close.index)}
    waits, full = [], []
    restopped = open_partial = unrecovered = 0
    for rows in result.fills:
        sold = None
        partial = False
        for row in rows:
            i = numbers[row['session']]
            if row['action'] == '清仓':
                if partial:
                    restopped += 1
                sold, partial = i, False
            elif sold is not None:
                if row['action'] == '建仓':
                    waits.append(i - sold)
                    partial = True
                if row['weight'] == 1.:
                    full.append(i - sold)
                    sold, partial = None, False
        open_partial += int(partial)
        unrecovered += int(sold is not None and not partial)
    return dict(reentries=len(waits), immediate=waits.count(1), full=len(full), restopped=restopped,
                open_partial=open_partial, unrecovered=unrecovered,
                median_wait=float(np.median(waits)) if waits else None,
                median_to_full=float(np.median(full)) if full else None)


def sensitivity(result: Replay, panel: Panel) -> dict:
    """事后分别重算同一批账户的汇总净值，绝不按完整度或未来涨跌筛选交易。"""
    n = len(panel.close)
    valid = panel.close.notna() & (panel.volume > 0)
    close = panel.close.where(valid)
    intraday = close / panel.open
    overnight = panel.open.where(valid) / close.ffill().shift()
    extreme = ((overnight > 3) | (overnight < 1/3) | (intraday > 3) | (intraday < 1/3)).any()
    missing = ~valid.iloc[-1].to_numpy()
    weight = np.where(missing, result.exposure[-1], 0.)
    stressed = float((result.equity[-1] * (1 - weight)).mean())

    def group(mask: np.ndarray) -> dict | None:
        if not mask.any():
            return None
        curve = np.r_[1., result.equity[:, mask].mean(axis=1)]
        return dict(count=int(mask.sum()), annual=float(curve[-1] ** (252/n) - 1),
                    max_drawdown=float((1 - curve / np.maximum.accumulate(curve)).max()))

    return dict(unpriced_positions=int((weight > 0).sum()), terminal_zero_nav=stressed,
                terminal_zero_annual=stressed ** (252/n) - 1,
                full_history=group(valid.all().to_numpy()), drop_early_end=group(~missing),
                drop_extremes=group(~extreme.to_numpy()), extreme_count=int(extreme.sum()))


def compare(result: Replay, control: Replay, panel: Panel) -> dict:
    """逐股对照，并在双方同日止损且没有跨段、缺口的起点上观察后续账户表现。"""
    difference = result.equity[-1] - control.equity[-1]
    draw = 1 - result.equity / np.maximum(1., np.maximum.accumulate(result.equity, axis=0))
    days = panel.close.index
    end = {i: b for a, b in folds(days) for i in range(a, b)}
    matched = []
    for j, (left, right) in enumerate(zip(result.fills, control.fills, strict=True)):
        stops = {r['session'] for r in right if r['action'] == '清仓'}
        matched += [(days.get_loc(r['session']), j) for r in left
                    if r['action'] == '清仓' and r['session'] in stops]
    changes = {}
    for horizon in (5, 20, 60):
        deltas = []
        for i, j in matched:
            last = i + horizon
            if last >= end[i] or not np.isfinite(panel.close.values[i:last+1, j]).all():
                continue
            deltas.append(result.equity[last, j] / result.equity[i, j]
                          - control.equity[last, j] / control.equity[i, j])
        changes[str(horizon)] = dict(n=len(deltas), mean=float(np.mean(deltas)) if deltas else None,
                                     median=float(np.median(deltas)) if deltas else None)
    return dict(wins=int((difference > 0).sum()), losses=int((difference < 0).sum()),
                ties=int((difference == 0).sum()), median_drawdown=float(np.median(draw.max(axis=0))),
                mean_gain_ex_top5=float(np.sort(difference)[:-5].mean()) if len(difference) > 5 else None,
                common_exits=len(matched), after_exit=changes)
