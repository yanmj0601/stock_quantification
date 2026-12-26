"""独立的多头决策模型。每次回放创建新状态，不继承历史策略。"""
from dataclasses import dataclass
from math import isfinite

import numpy as np

from evoquant.services.timing_experiment import TimingContext


@dataclass(frozen=True, slots=True)
class Rules:
    stop: float = 8.
    trail: float = 14.
    confirm: int = 7
    wait: int = 25
    initial: float = .3
    box_size: float = .7
    breadth: float = .3
    stress: float = 28.

    def __post_init__(self) -> None:
        if (type(self.confirm) is not int or type(self.wait) is not int
                or not 1 <= self.confirm <= 250 or not 0 <= self.wait <= 250):
            raise ValueError('确认与等待必须是合理的交易日数')
        for key in ('stop', 'trail', 'initial', 'box_size', 'breadth', 'stress'):
            value = getattr(self, key)
            if type(value) not in (int, float) or not isfinite(value) or value <= 0:
                raise ValueError(f'{key} 必须是正数')
            object.__setattr__(self, key, float(value))
        if max(self.initial, self.box_size, self.breadth) > 1:
            raise ValueError('仓位与宽度不能大于 1')


LABELS = {
    1: '入场 · 突破或趋势信号，量比至少1.2', 3: '入场风险止损',
    4: '高点回撤保护', 5: '均线趋势破坏',
    10: '入场 · 近5日涨幅超过2倍ATR且收在MA5上方',
    13: '试仓 · MA20未上行', 16: '恢复加仓 · 收涨并站上MA20',
    19: '趋势破位等待到期', 21: '入场 · 震荡跌破箱底后收回',
    23: '箱顶回落', 24: '箱底失守',
}


def entries(f: dict, flat: np.ndarray, cfg: Rules) -> tuple[np.ndarray, np.ndarray]:
    signal = np.zeros(len(flat), np.int8)
    signal[flat & f['pulse']] = 10
    signal[flat & f['entry']] = 1
    signal[(signal > 0) & f['probe']] = 13
    signal[flat & (signal == 0) & f['spring']] = 21
    signal[f['bear']] = 0
    weights = (signal != 0).astype(float)
    weights[signal == 13] = cfg.initial
    weights[signal == 21] = cfg.box_size
    return signal, weights


def paused(market: dict, day: int, cfg: Rules) -> bool:
    return not (market['breadth'][day] >= cfg.breadth and market['vix'][day] < cfg.stress)


class Strategy:
    def __init__(self, x: dict, cfg: Rules):
        self.x, self.cfg = x, cfg
        n = len(x['symbols'])
        self.basis, self.first_atr, self.peak = (np.zeros(n) for _ in range(3))
        self.partial, self.box, self.invested = (np.zeros(n, bool) for _ in range(3))
        self.waiting, self.streak = (np.zeros(n, int) for _ in range(2))
        self.pending = np.zeros(n, np.int8)

    def exits(self, signal: np.ndarray, held: np.ndarray, live: np.ndarray,
              f: dict, price: np.ndarray) -> np.ndarray:
        cfg = self.cfg
        self.streak[~live | ~f['broken']] = 0
        self.streak[live & f['broken']] += 1
        broken = self.streak >= cfg.confirm
        stop = held & (price <= self.basis - cfg.stop*self.first_atr)
        trail = (held & (self.peak >= self.basis + 3*self.first_atr)
                 & (price <= self.peak - cfg.trail*f['atr']))
        trend = held & broken & ~stop & ~trail
        self.waiting[~trend] = 0
        self.waiting[trend] += 1
        signal[held & self.box & f['box_fail']] = 24
        signal[held & self.box & f['box_exit']] = 23
        signal[trend & (self.waiting > cfg.wait)] = 19
        signal[trend & f['reversal']] = 5
        signal[trail] = 4
        signal[stop] = 3
        return broken

    def plan(self, day: int, position: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        x, cfg = self.x, self.cfg
        live, price = x['live'][day], x['close'][day]
        f = {key: array[day] for key, array in x['signals'].items()}
        held = live & (position > 0)
        opened = held & ~self.invested
        self.invested = position > 0
        self.basis[opened] = x['open'][day, opened]
        self.first_atr[opened] = x['signals']['atr'][max(day-1, 0), opened]
        self.peak[opened] = self.basis[opened]
        self.peak[held] = np.maximum(self.peak[held], price[held])

        # 只依据下一开盘真正成交的目标更新试仓和箱体状态。缺线即撤单。
        self.box[~self.invested] = False
        self.box[held & (self.pending == 21)] = True
        self.partial[~self.invested] = False
        self.partial[held & (self.pending != 0)] = False
        self.partial[held & (((self.pending == 13) & (cfg.initial < 1))
                             | ((self.pending == 21) & (cfg.box_size < 1)))] = True

        signal, weights = entries(f, live & ~self.invested, cfg)
        broken = self.exits(signal, held, live, f, price)
        add = held & self.partial & (signal == 0) & f['add'] & ~broken
        signal[add], weights[add] = 16, 1.
        if paused(x['market'], day, cfg):
            signal[weights > 0] = 0
            weights.fill(0.)
        self.pending = signal.copy()
        return signal, weights

    def decide(self, context: TimingContext) -> dict[str, dict]:
        symbols = self.x['symbols']
        positions = np.fromiter((context.positions[s] for s in symbols), float)
        actions, weights = self.plan(self.x['index'][context.session], positions)
        return {symbols[j]: dict(weight=float(weights[j]), reason=LABELS[actions[j]])
                for j in np.flatnonzero(actions)}
