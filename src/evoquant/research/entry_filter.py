"""在信号日已满足均线退出条件时阻止新开仓，不修改持仓的卖出规则。"""
from dataclasses import dataclass

import numpy as np

from evoquant.research.timing_entries import TimingRules


@dataclass(frozen=True, slots=True)
class EntryFilter:
    timing: TimingRules
    block_conflict: bool = True

    def __post_init__(self) -> None:
        if self.block_conflict is not True or self.timing.exit_mode != 'normal':
            raise ValueError('买卖冲突过滤仅适用于常规均线退出')


def filter_inputs(x: dict, cfg: EntryFilter) -> dict:
    signals = x['signals'].copy()
    streak = np.zeros(len(x['symbols']), dtype=int)
    conflict = np.zeros_like(x['live'])
    for i, broken in enumerate(signals['broken']):
        streak = np.where(x['live'][i] & broken, streak+1, 0)
        conflict[i] = (streak >= cfg.timing.rules.confirm) & signals['reversal'][i]
    for key in ('entry', 'pulse', 'spring', 'reclaim'):
        signals[key] = signals[key] & ~conflict
    return dict(x, signals=signals)
