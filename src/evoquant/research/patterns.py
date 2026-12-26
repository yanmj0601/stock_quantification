"""在四状态交易规则前切换因果判别器，不修改持仓和成交逻辑。"""
from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np

from evoquant.research.features import _lag, _rolling
from evoquant.research.regimes import DOWN, RANGE, TURN, UP, RegimeRules

NAMES = dict(swings='确认高低点', strength='ADX 与效率', weekly='周日线共振',
             channel='回归通道', reversal='反转确认', consensus='组合确认')


@dataclass(frozen=True, slots=True)
class PatternRules:
    detector: str
    rules: RegimeRules

    def __post_init__(self) -> None:
        if not isinstance(self.detector, str) or self.detector not in NAMES:
            raise ValueError('未知形态判别器')


def swing_direction(high: np.ndarray, low: np.ndarray) -> np.ndarray:
    """左右各两根确认，不把信息回填到极值出现日。"""
    def last_pair(values: np.ndarray) -> np.ndarray:
        result = np.zeros(len(values), dtype=np.int8)
        if len(values) < 5:
            return result
        frames = np.lib.stride_tricks.sliding_window_view(values, 5)
        pivot = np.flatnonzero((frames[:, 2] == frames.max(axis=1))
                               & ((frames == frames[:, 2, None]).sum(axis=1) == 1)) + 2
        if len(pivot) >= 2:
            days = np.arange(len(values))
            last = np.searchsorted(pivot+2, days, side='right') - 1
            ok = (last >= 1) & (days - pivot[last-1] <= 40)
            result[ok] = np.sign(values[pivot[last[ok]]] - values[pivot[last[ok]-1]])
        return result
    tops, bottoms = last_pair(high), -last_pair(-low)
    return np.where(tops == bottoms, tops, 0)


def _wilder(values: np.ndarray) -> np.ndarray:
    result = np.full(len(values), np.nan)
    if len(values) >= 14:
        result[13] = values[:14].mean()
        for i in range(14, len(values)):
            result[i] = (13*result[i-1] + values[i])/14
    return result


def adx_direction(high: np.ndarray, low: np.ndarray, close: np.ndarray) -> np.ndarray:
    """方向指标的共同波幅分母在 DX 比值中抵消，零分母作无方向处理。"""
    result = np.zeros(len(close), dtype=np.int8)
    if len(close) < 28:
        return result
    rises, falls = np.diff(high), -np.diff(low)
    plus = _wilder(np.where((rises > falls) & (rises > 0), rises, 0.))
    minus = _wilder(np.where((falls > rises) & (falls > 0), falls, 0.))
    total = plus+minus
    dx = np.divide(100*abs(plus-minus), total, out=np.zeros_like(total), where=total > 0)
    adx = _wilder(dx[13:])
    moves = np.abs(np.diff(close, prepend=close[0]))
    path = _rolling(moves, 20, np.sum, lag=0)
    net = close - _lag(close, 20)
    valid = ((adx >= 20) & (abs(net[14:]) >= .25*path[14:])
             & ((plus-minus)[13:]*net[14:] > 0))
    result[14:] = np.where(valid, np.sign(net[14:]), 0)
    return result


def weekly_direction(days: list[date], close: np.ndarray) -> np.ndarray:
    """只在下一周使用已结束一周的最后收盘，周缺口重置预热。"""
    result = np.zeros(len(days), dtype=np.int8)
    weeks = []
    previous = None
    direction = 0
    for i, day in enumerate(days):
        monday = day - timedelta(days=day.weekday())
        if monday != previous:
            if previous and (monday-previous).days == 7:
                weeks.append(close[i-1])
            else:
                weeks.clear()
            direction = 0
            if len(weeks) >= 9:
                mean = sum(weeks[-8:])/8
                if weeks[-1] > max(mean, weeks[-9]):
                    direction = 1
                elif weeks[-1] < min(mean, weeks[-9]):
                    direction = -1
            previous = monday
        result[i] = direction
    return result


def regression_direction(close: np.ndarray, atr: np.ndarray) -> np.ndarray:
    result = np.zeros(len(close), dtype=np.int8)
    if len(close) > 20:
        around = np.lib.stride_tricks.sliding_window_view(close, 21)[:, :-1]
        mean = around.mean(axis=1)
        centered = around - mean[:, None]
        t = np.arange(20) - 9.5
        slope = centered @ t / (t @ t)
        variance = np.sum(centered**2, axis=1)
        fit = np.divide(slope**2*(t @ t), variance, out=np.zeros_like(slope), where=variance > 0)
        prediction = mean + 10.5*slope
        ok = ((fit >= .4) & (20*abs(slope) >= 1.5*atr[20:])
              & ((close[20:]-prediction)*np.sign(slope) >= -atr[20:]))
        result[20:] = np.where(ok, np.sign(slope), 0)
    return result


def detect(days: list[date], high: np.ndarray, low: np.ndarray, close: np.ndarray,
           atr: np.ndarray, original: np.ndarray) -> dict[str, np.ndarray]:
    ma = _rolling(close, 20, np.mean)
    week = weekly_direction(days, close)
    weekly = np.where(((close-ma)*week > 0) & ((ma-_lag(ma, 5))*week > 0), week, 0)
    directions = dict(swings=swing_direction(high, low), strength=adx_direction(high, low, close),
                      weekly=weekly, channel=regression_direction(close, atr))
    votes = np.array(list(directions.values()))
    pos, neg = (votes > 0).sum(axis=0), (votes < 0).sum(axis=0)
    directions['consensus'] = np.select([(pos >= 2) & (neg == 0), (neg >= 2) & (pos == 0)],
                                        [1, -1], 0)
    turn = original == TURN
    repaired = turn & (close > ma) & ((close > _rolling(high, 5, np.max))
                                      | (_lag(close, 1) > _lag(ma, 1)))
    output = {'reversal': np.where(turn & ~repaired, 0, original).astype(np.int8)}
    for name, direction in directions.items():
        # 方向确认需连续两根。一旦失去方向证据就退回未确认，不能默认归入箱体。
        same = direction == _lag(direction, 1)
        box = (original == RANGE) & (direction == 0)
        if name == 'consensus':
            box &= (pos+neg <= 1)
        state = np.select([repaired if name == 'consensus' else turn, same & (direction > 0),
                           same & (direction < 0), box], [TURN, UP, DOWN, RANGE], 0)
        state[:20] = 0
        output[name] = state.astype(np.int8)
    return output


def add_patterns(x: dict, group: dict) -> None:
    x['detectors'] = {name: np.zeros_like(x['signals']['state']) for name in NAMES}
    for j, symbol in enumerate(x['symbols']):
        live = x['live'][:, j]
        days = [x['days'][i] for i in np.flatnonzero(live)]
        bars = [group[symbol][d] for d in days]
        high, low = np.array([r.high for r in bars]), np.array([r.low for r in bars])
        states = detect(days, high, low, x['close'][live, j], x['signals']['atr'][live, j],
                        x['signals']['state'][live, j])
        for key, state in states.items():
            x['detectors'][key][live, j] = state
