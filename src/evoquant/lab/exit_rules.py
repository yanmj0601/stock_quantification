"""只允许更改退出条件的单股课题。"""
import numpy as np
import pandas as pd

from .data import Panel
from .reference_positions import _reference_positions


def controlled_exit(panel: Panel, ref: pd.DataFrame, formula: pd.DataFrame, *,
                    stop: float | None = None) -> pd.DataFrame:
    """只允许提前退出。卖单实际成交后，等基线结束这一段持仓才能重新入场。"""
    if not formula.index.equals(ref.index) or not formula.columns.equals(ref.columns):
        raise ValueError('退出公式与基线未对齐')
    live, held = _reference_positions(panel, ref)
    orders = ref.to_numpy(dtype=float, copy=True)
    orders[~live] = np.nan
    basis = np.zeros(orders.shape[1])
    trigger = formula.to_numpy(dtype=float) > 0
    opening, close = panel.open.values, panel.close.values
    for i, active in enumerate(live):
        if i:
            pending = orders[i - 1]
            bought = active & (pending > 0) & (basis == 0)
            basis[bought] = opening[i, bought]
            basis[active & (pending == 0)] = 0
        invested = basis > 0
        # 已经提前退出时，基线的加仓不能变成第二次建仓。撤单不切换阶段。
        orders[i, (held[i] > 0) & ~invested] = np.nan
        sell = trigger[i]
        if stop is not None:
            sell = sell | (close[i] <= basis * (1 - stop))
        orders[i, active & invested & sell] = 0.
    return pd.DataFrame(orders, index=ref.index, columns=ref.columns)
