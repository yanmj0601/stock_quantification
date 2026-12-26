"""按次开真实成交维护基线持仓，供退出实验和组合过滤共享。"""
import numpy as np
import pandas as pd

from .data import Panel


def _reference_positions(panel: Panel, ref: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """次开只处理前一日的指令。停牌时撤单，不撤销更早已经成交的持仓。"""
    if not ref.index.equals(panel.close.index) or not ref.columns.equals(panel.close.columns):
        raise ValueError('基线指令与训练行情未对齐')
    live = np.isfinite(panel.close.values) & (panel.volume.values > 0)
    orders = ref.to_numpy(dtype=float)
    held = np.zeros_like(orders)
    for i in range(1, len(held)):
        traded = live[i] & live[i - 1] & np.isfinite(orders[i - 1])
        held[i] = np.where(traded, orders[i - 1], held[i - 1])
    return live, held


def reference_targets(panel: Panel, ref: pd.DataFrame) -> pd.DataFrame:
    """组合过滤只读收盘时已知的当日新意图或实际延续的目标。"""
    live, held = _reference_positions(panel, ref)
    return ref.where(ref.notna(), held).where(live)
