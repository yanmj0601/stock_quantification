"""在原持仓和风控规则上独立测试买入时机与趋势退出。"""
from dataclasses import dataclass, replace

import numpy as np

from evoquant.research.features import _lag, _rolling
from evoquant.research.robot import LABELS, Rules, Strategy, paused
from evoquant.services.timing_experiment import TimingContext


@dataclass(frozen=True, slots=True)
class TimingRules:
    rules: Rules
    policy: str = 'timing'
    reclaim: bool = False
    limit_chase: bool = False
    exit_mode: str = 'normal'

    def __post_init__(self) -> None:
        if (self.policy != 'timing' or self.exit_mode not in ('normal', 'bounce', 'weak_market')
                or type(self.reclaim) is not bool or type(self.limit_chase) is not bool):
            raise ValueError('买卖点实验参数无效')


def candidate(parent: Rules | TimingRules, changes: dict) -> TimingRules:
    if set(changes) - {'policy', 'reclaim', 'limit_chase', 'exit_mode', 'confirm'}:
        raise ValueError('未注册的买卖点参数')
    base = TimingRules(parent) if isinstance(parent, Rules) else parent
    params = changes.copy()
    confirm = params.pop('confirm', base.rules.confirm)
    return replace(base, rules=replace(base.rules, confirm=confirm), **params)


def add_signals(x: dict, group: dict) -> None:
    flags = x['signals']
    for key in ('reclaim', 'extended', 'depressed'):
        flags[key] = np.zeros_like(x['live'])
    for j, symbol in enumerate(x['symbols']):
        live = np.flatnonzero(x['live'][:, j])
        c = x['close'][live, j]
        low = np.array([group[symbol][x['days'][i]].low for i in live])
        atr = flags['atr'][live, j]
        ma10 = _rolling(c, 10, np.mean)
        ma20 = _rolling(c, 20, np.mean)
        prev = _lag(c, 1)
        # 前一收盘与当时可见均线比较，避免把今日价格放进参照线。
        flags['reclaim'][live, j] = ((prev <= _lag(ma10, 1)) & (c > ma10) & (c > prev)
                                     & (c <= ma20 + atr) & (atr < .08*c)
                                     & np.array([group[symbol][x['days'][i]].volume > 0 for i in live]))
        flags['extended'][live, j] = c > _rolling(low, 10, np.min) + 3*atr
        flags['depressed'][live, j] = c < ma10 - atr


class TimingStrategy:
    def __init__(self, x: dict, cfg: TimingRules):
        self.x, self.cfg = x, cfg
        self.base = Strategy(x, cfg.rules)

    def plan(self, day: int, position: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        x, cfg = self.x, self.cfg
        f, market = x['signals'], x['market']
        signal, weights = self.base.plan(day, position)
        if cfg.reclaim and not paused(market, day, cfg.rules):
            entry = (x['live'][day] & (position == 0) & (signal == 0)
                     & f['reclaim'][day] & ~f['bear'][day])
            signal[entry], weights[entry] = 31, 1.
            probe = entry & f['probe'][day]
            signal[probe], weights[probe] = 32, cfg.rules.initial
        if cfg.limit_chase:
            skip = (position == 0) & (weights > 0) & f['extended'][day]
            signal[skip], weights[skip] = 0, 0.
        # 只延后均线退出，保留硬止损、移动保护、箱体退出和破位等待上限。
        trend = ((signal == 5) & (self.base.waiting <= cfg.rules.wait)
                 & ~(self.base.box & (f['box_exit'][day] | f['box_fail'][day])))
        if cfg.exit_mode == 'bounce':
            signal[trend & f['depressed'][day]] = 0
        if (cfg.exit_mode == 'weak_market' and market['breadth'][day] >= .45
                and market['vix'][day] < 22):
            signal[trend] = 0
        # 原账户以试仓标志识别次日成交后的加仓资格。
        self.base.pending = np.where(signal == 32, 13, signal)
        return signal, weights

    def decide(self, context: TimingContext) -> dict[str, dict]:
        symbols = self.x['symbols']
        positions = np.fromiter((context.positions[s] for s in symbols), float)
        actions, weights = self.plan(self.x['index'][context.session], positions)
        labels = {**LABELS, 31: '回踩收复 MA10', 32: '试仓 · 回踩收复 MA10'}
        return {symbols[j]: dict(weight=float(weights[j]), reason=labels[actions[j]])
                for j in np.flatnonzero(actions)}
