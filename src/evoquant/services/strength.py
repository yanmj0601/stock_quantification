"""组合回放的可选多因子评分，仅使用排名日及之前的行情。"""
import numpy as np
import pandas as pd

from evoquant.services.research_panel import Panel, conditional_beta

PERIODS = (5, 10, 20, 60)


def _percentile(values: pd.Series) -> pd.Series:
    valid = values.count()
    if valid < 2:
        return pd.Series(.5, index=values.index)
    return ((values.rank() - 1) / (valid - 1)).fillna(.5)


def scores(panel: Panel, end: int) -> pd.DataFrame:
    if end < 60 or end >= len(panel.close):
        return pd.DataFrame(columns=['score'], dtype=float)
    window = slice(end - 60, end + 1)
    prices = panel.close.iloc[window].to_numpy(dtype=float)
    volumes = panel.volume.iloc[window].to_numpy(dtype=float)
    eligible = (np.isfinite(prices) & (prices > 0) & np.isfinite(volumes) & (volumes > 0)).all(axis=0)
    eligible &= np.median(prices[-20:] * volumes[-20:], axis=0) >= panel.min_turnover
    if not eligible.any():
        return pd.DataFrame(columns=['score'], dtype=float)
    prices, volumes = prices[:, eligible], volumes[:, eligible]
    last = prices[-1]
    daily = prices[1:] / prices[:-1] - 1
    data = pd.DataFrame({f'r{n}': last / prices[-n-1] - 1 for n in PERIODS},
                        index=panel.close.columns[eligible])
    base = panel.benchmark.iloc[window].to_numpy(dtype=float)
    if np.all(np.isfinite(base) & (base > 0)):
        moves = base[1:] / base[:-1] - 1
        data['up_beta'] = conditional_beta(moves, daily, True)
        data['down_beta'] = conditional_beta(moves, daily, False)
    else:
        data['up_beta'] = data['down_beta'] = np.nan

    ma20 = prices[-20:].mean(axis=0)
    ma50 = prices[-50:].mean(axis=0)
    trend = (last > ma20) & (ma20 > ma50) & (ma20 > prices[-25:-5].mean(axis=0))
    data['acceleration'] = data.r5 - (prices[-6] / prices[-11] - 1)
    data['flow'] = (np.sign(daily[-20:]) * volumes[-20:]).sum(axis=0) / volumes[-20:].sum(axis=0)
    data['breakout'] = last / prices[-21:-1].max(axis=0) - 1
    p = data.apply(_percentile)
    data['score'] = (10 * (p.r10 + p.r20 + p.r60) + 20 * trend + 15 * p.acceleration
                     + 15 * p.up_beta + 10 * p.flow + 10 * (1 - p.down_beta) + 5 * p.breakout)
    # 同分时按代码排序，和组合选股使用同一顺序。
    return data[['score']].sort_index().sort_values('score', ascending=False, kind='stable')
