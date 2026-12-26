"""识别同源日线之间稳定的价格复权比例。"""
from collections.abc import Mapping
from statistics import median

from evoquant.providers.base import ProviderBar


def overlap_scale(rows: Mapping[str, ProviderBar], cached: Mapping[str, float],
                missing: set[str]) -> float | None:
    """仅在同源重叠价格比例稳定时换算缺失日线。"""
    ratios = [cached[day] / bar.close for day, bar in rows.items()
              if day in cached and day not in missing and cached[day] > 0]
    if len(ratios) < 5:
        return None
    factor = median(ratios)
    return factor if max(abs(ratio / factor - 1) for ratio in ratios) <= 0.001 else None
