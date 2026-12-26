"""在同一日历和同一初始账户上比较主动组合与指数。"""
from __future__ import annotations

import numpy as np

from evoquant.services.research_panel import conditional_beta


def measure(nav: np.ndarray, spy: np.ndarray, days: list[str], parts: int) -> tuple[dict, list[dict]]:
    """两条净值均带首日前的起始值。分折不清仓、不重置高点。"""
    moves = nav[1:] / nav[:-1] - 1
    benchmark = spy[1:] / spy[:-1] - 1
    drawdown = 1 - nav / np.maximum.accumulate(nav)
    high = 0
    longest = 0
    for i, magnitude in enumerate(drawdown):
        if magnitude <= 0:
            high = i
        longest = max(longest, i-high)
    annual = float((nav[-1] / nav[0]) ** (252 / len(days)) - 1)
    benchmark_annual = float((spy[-1] / spy[0]) ** (252 / len(days)) - 1)
    folds = []
    for region in np.array_split(np.arange(len(days)), min(len(days), parts)):
        first, last = region[0], region[-1]
        profit = float(nav[last+1] / nav[first] - 1)
        base = float(spy[last+1] / spy[first] - 1)
        folds.append(dict(start=days[first], end=days[last], net_return=profit,
                          benchmark=base, excess=profit-base))
    metrics = dict(net_return=float(nav[-1]/nav[0]-1), annual=annual,
                   excess=annual - benchmark_annual, max_drawdown=float(drawdown.max()),
                   underwater_days=longest, worst_fold_excess=min(f["excess"] for f in folds),
                   winning_folds=sum(f["excess"] > 0 for f in folds),
                   exposure=1., turnover=0., cost=0.)
    for key, mask in [("", None), ("up_", True), ("down_", False)]:
        beta = conditional_beta(benchmark, moves[:, None], mask)[0]
        metrics[key+"beta"] = float(beta) if np.isfinite(beta) else None
        if mask is not None:
            direction = benchmark > 0 if mask else benchmark < 0
            metrics[key+"capture"] = (float(moves[direction].sum()/benchmark[direction].sum())
                                      if direction.any() else None)
    return metrics, folds


def effects(groups: dict[str, dict]) -> dict[str, float]:
    """保留同时具有全部对照的年化收益率差，不把交互项和单项重复相加。"""
    annual = {name: item["annual"] for name, item in groups.items()}
    out = {f"{a}-{b}": annual[a]-annual[b]
           for a, b in [("C", "B"), ("G0", "B"), ("G", "G0"), ("G", "C"),
                        ("E", "D"), ("F", "D"), ("G", "E"), ("H", "G")]
           if a in annual and b in annual}
    if "F-D" in out:
        out["G-E-F+D"] = out["G-E"] - out["F-D"]
    return out
