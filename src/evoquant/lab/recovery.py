"""固定入场、成交与硬止损，仅对照止损后回补与持仓中加减仓两个开关。"""
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .data import Panel
from .timing import Replay


RAW = 'where((max(close,3) < mean(close,60)),0.5,where((min(close,2) > mean(close,60)),1,0.8))'
BANDS = ('where(max(close,3) < mean(close,60) * 0.98,0.5,'
         'where(min(close,2) > mean(close,60) * 1.02,1,0.8))')


@dataclass(frozen=True)
class Policy:
    guard: bool
    band: bool


def intents(panel: Panel, raw: pd.DataFrame, bands: pd.DataFrame,
            policy: Policy, stop: float = .18) -> pd.DataFrame:
    """只跟踪是否持仓与首次成交价。真实成交、费用和资金均交给原有回放器。"""
    close = panel.close
    for frame in (raw, bands):
        if not frame.index.equals(close.index) or not frame.columns.equals(close.columns):
            raise ValueError('信号与行情未对齐')
    if not 0 < stop < 1:
        raise ValueError('止损比例越界')
    live = np.isfinite(close.values) & (panel.volume.values > 0)
    orders = np.full(close.shape, np.nan)
    basis = np.zeros(close.shape[1])
    blocked = np.zeros_like(basis, bool)
    for i, active in enumerate(live):
        if i:
            # 上日指令仅在今日开盘可成交时生效。遇缺口撤单，不能假定已清仓。
            prev = orders[i - 1]
            bought = active & (prev > 0) & (basis == 0)
            sold = active & (prev == 0) & (basis > 0)
            basis[bought] = panel.open.values[i, bought]
            basis[sold] = 0
            blocked[bought] = False
            blocked[sold] = policy.guard

        held = basis > 0
        target = orders[i]
        target[active] = raw.values[i, active]
        target[blocked & (target != 1)] = np.nan
        if policy.band:
            # 中性区保留现有股数。首次入场和重新入场都用未经加宽的原式。
            zone = bands.values[i]
            target[active & held] = np.where(zone == .8, np.nan, zone)[active & held]
        target[active & held & (close.values[i] <= basis * (1 - stop))] = 0.
    return pd.DataFrame(orders, index=close.index, columns=close.columns)


def describe(replay: Replay, panel: Panel) -> dict:
    """全窗口按成交日配对。期末未回补的清仓保留在分母，等待天数只统计已配对交易。"""
    dates = panel.close.index
    waits = []
    exits = stops = 0
    for fills in replay.fills:
        sold = None
        for row in fills:
            if row['action'] == '清仓':
                exits += 1
                stops += int(row['reason'] == '硬止损')
                sold = dates.get_loc(row['session'])
            elif row['action'] == '建仓' and sold is not None:
                waits.append(int(dates.get_loc(row['session']) - sold))
                sold = None
    immediate = waits.count(1)
    end = replay.equity[-1]
    result = dict(stops=stops, reentries=len(waits), immediate_reentries=immediate,
                  immediate_rate=immediate / exits if exits else None,
                  median_wait=float(np.median(waits)) if waits else None,
                  unrecovered=exits - len(waits))
    if len(end) > 5:
        # 事后集中度敏感性，不能回流到标的选择或交易。
        result['annual_ex_top5'] = float(np.sort(end)[:-5].mean() ** (252 / len(dates)) - 1)
    return result
