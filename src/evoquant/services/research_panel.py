"""按市场交易日对齐的研究输入，不填补缺失行情。"""
from dataclasses import dataclass

import numpy as np
import pandas as pd

from evoquant.domain import Market

BENCHMARKS = {Market.US: 'SPY', Market.CN: '000300.SH'}


@dataclass
class Panel:
    close: pd.DataFrame
    volume: pd.DataFrame
    benchmark: pd.Series
    min_turnover: float = 1_000_000

    def __post_init__(self) -> None:
        if (not self.close.index.equals(self.benchmark.index)
                or not self.close.index.equals(self.volume.index)
                or not self.close.columns.equals(self.volume.columns)
                or not self.close.index.is_monotonic_increasing
                or not self.close.index.is_unique or not self.close.columns.is_unique):
            raise ValueError('行情与基准日期或股票列未对齐')


def conditional_beta(market: np.ndarray, stocks: np.ndarray, up: bool | None = None) -> np.ndarray:
    """按基准涨跌分组，以带截距回归斜率衡量弹性。"""
    mask = np.isfinite(market) if up is None else ((market > 0) if up else (market < 0))
    x = market[mask]
    centered = x - x.mean() if len(x) else x
    variance = centered @ centered
    if len(x) < 10 or variance < 1e-12:
        return np.full(stocks.shape[1], np.nan)
    return (centered @ stocks[mask]) / variance
