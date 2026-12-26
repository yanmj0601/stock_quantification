"""一次准备日线特征，各试验只切换参数；全部滚动边界排除当日。"""
from datetime import date

import numpy as np

from evoquant.services.timing_experiment import DailyBar, tradable


def _rolling(values: np.ndarray, window: int, fn, lag: int = 1) -> np.ndarray:
    """默认排除信号日，按标的有效交易日计算。"""
    result = np.full(len(values), np.nan)
    start = window - 1 + lag
    if start < len(values):
        views = np.lib.stride_tricks.sliding_window_view(values, window)
        result[start:] = fn(views[:len(values)-start], axis=1)
    return result


def _lag(values: np.ndarray, n: int) -> np.ndarray:
    result = np.full(len(values), np.nan)
    result[n:] = values[:-n]
    return result


def market_inputs(days: list[date], train: dict, vix: dict[date, float]) -> dict:
    """宽度分母仅计当日有报价且已有50根历史的训练股，VIX滞后一日。"""
    index = {d: i for i, d in enumerate(days)}
    hits, count = (np.zeros(len(days), int) for _ in range(2))
    for bars in train.values():
        used = sorted(d for d in bars if d in index and tradable(bars[d]))
        close = np.array([bars[d].close for d in used], float)
        avg = _rolling(close, 50, np.mean)
        idx = [index[d] for d in used]
        hits[idx] += close > avg
        count[idx] += np.isfinite(avg)
    ratio = np.divide(hits, count, out=np.full(len(days), np.nan), where=count > 0)
    previous = max((d for d in vix if d < days[0]), default=None)
    lagged = np.array([vix.get(d, np.nan) for d in [previous, *days[:-1]]], float)
    if not np.all(np.isfinite(lagged) & (lagged > 0)):
        raise ValueError('缺少决策所需的前一交易日 VIX')
    return dict(breadth=ratio, count=count, vix=lagged)


def channel(close: np.ndarray, atr: np.ndarray) -> np.ndarray:
    """前 40 根收盘线性回归的一日外推通道。"""
    result = np.zeros(len(close), bool)
    if len(close) < 41:
        return result
    past = np.lib.stride_tricks.sliding_window_view(close, 41)[:, :-1]
    x = np.arange(40) - 19.5
    slope = (past * x).sum(axis=1) / (x @ x)
    residual = past - past.mean(axis=1)[:, None] - slope[:, None] * x
    center = past.mean(axis=1) + 20.5 * slope
    radius = np.maximum(1.75 * residual.std(axis=1), atr[40:])
    result[40:] = ((slope * 40 > 1.5 * atr[40:]) & (close[40:] >= center - radius)
                   & (close[40:] <= center + radius + .5 * atr[40:]))
    return result


def stock_signals(rows: list[DailyBar]) -> dict:
    h, low, c, v = np.array([(b.high, b.low, b.close, b.volume) for b in rows], float).T
    prev = _lag(c, 1)
    tr = np.maximum(h, prev) - np.minimum(low, prev)
    atr = np.maximum(_rolling(tr, 14, np.mean), prev * .001)
    tr[0] = h[0] - low[0]
    # 启动信号允许用 5 日波幅预热，原突破信号仍要求完整的 14 日波幅。
    fast_atr = np.where(np.isfinite(atr), atr, np.maximum(_rolling(tr, 5, np.mean), prev * .001))
    m5, m10, m20, m50, m150 = (_rolling(c, n, np.mean) for n in (5, 10, 20, 50, 150))
    rising = m20 > _lag(m20, 5)
    flat = m20 <= _lag(m20, 5)
    slope = _lag(m50, 10)
    avg = _rolling(v, 20, np.mean)
    top = _rolling(h, 20, np.max)
    floor = _rolling(low, 20, np.min)
    warm = np.arange(len(c)) >= 60
    firm = c >= low + .6 * (h - low)
    volume = (v > 0) & (v >= 1.1 * avg)
    support = (((low <= m20 + .4*atr) & (c >= m20) & rising)
               | ((low <= m50 + .4*atr) & (c >= m50) & (m50 > _lag(m50, 5))))
    votes = np.sum([channel(c, atr), support, volume & (c - low >= .6*(h - low)), c > top], axis=0)
    momentum = (c > _rolling(h, 10, np.max)) & rising
    reclaim = (prev <= m20) & (c > m20) & (c > m50)
    prior = (warm & (c > prev) & (c > m20) & (v > 0) & (atr <= .08*c)
             & (((votes >= 2) & rising & (m20 > m50) & volume) | ((votes >= 1) & (momentum | reclaim))))
    early = ~warm & (c > top) & (m5 > m20) & firm & (v > 0) & (atr <= .08*c)
    pulse = ((c > prev) & firm & (v > 0) & (fast_atr <= .08*c)
             & (c - _lag(c, 5) > 2*fast_atr) & (c > m5))

    up = (m20 > m50) & (m50 > slope) & (c >= m20)
    down = (m20 < m50) & (m50 < slope) & (c < m20)
    turn = (_rolling(down, 15, np.sum) >= 3) & ~up & (c > m10) & (c > _lag(c, 3))
    down &= ~turn
    width = top - floor
    box = (~up & ~down & ~turn & (abs(m20 - _lag(m20, 5)) < .8*fast_atr)
           & (width >= 2*fast_atr) & (width <= 7*fast_atr) & (avg > 0))
    spring = (box & (c > prev) & (c >= low + .55*(h-low)) & (v > 0)
              & (fast_atr < c*.08) & (low < floor) & (c > floor))
    broken = np.where(np.isfinite(m150), (c < m150) & flat, warm & (c < m50) & ~rising)
    broken |= ~warm & (c < m20) & flat
    return dict(atr=fast_atr, entry=(early | prior) & (v >= 1.2*avg), pulse=pulse,
                probe=~rising, add=(c > prev) & (c > m20), bear=down, spring=spring,
                reversal=(m20 < m50) & (m50 <= slope), broken=broken,
                box_exit=(h >= top - .35*fast_atr) & (c < top) & (c < prev),
                box_fail=c < floor - .5*fast_atr)


def prepare(days: list[date], bars: dict[str, dict[date, DailyBar]], market: dict) -> dict:
    index = {d: i for i, d in enumerate(days)}
    shape = (len(days), len(bars))
    opening, close = (np.full(shape, np.nan) for _ in range(2))
    flags = {}
    for j, data in enumerate(bars.values()):
        used = sorted(day for day in data if day in index and tradable(data[day]))
        if not used:
            raise ValueError('股票无可用日线')
        ix = [index[day] for day in used]
        rows = [data[d] for d in used]
        opening[ix, j] = [r.open for r in rows]
        close[ix, j] = [r.close for r in rows]
        for name, values in stock_signals(rows).items():
            if name not in flags:
                flags[name] = np.zeros(shape, dtype=values.dtype)
            flags[name][ix, j] = values
    return dict(market=market, days=days, symbols=list(bars), index=index, open=opening, close=close,
                live=np.isfinite(close), signals=flags)
