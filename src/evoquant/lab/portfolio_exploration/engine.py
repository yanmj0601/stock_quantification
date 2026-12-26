"""固定训练池组合探索。按收盘资料决策，次开执行，严格隔离各组资金。"""
from __future__ import annotations

from dataclasses import replace

import numpy as np
import pandas as pd

from ..data import Panel
from ..formula import calculate
from ..portfolio.engine import _plan, _positions
from ..portfolio.ledger import Ledger
from ..portfolio.metrics import effects, measure
from ..portfolio.selection import Ranking, Rules, Selection
from .models import Strategy


def _market(data: Selection, i: int, rank: Ranking, mode: str) -> float:
    if mode == "off":
        return 1.
    if mode == "standard":
        return rank.budget
    breadth = (rank.breadth - .20) / .40
    volatility = (40. - data.vix[i]) / 20.
    trend = 1. if data.spy[i] >= data.spy[i-59:i+1].mean() else .40
    return float(max(0., min(breadth, volatility, trend)))


def _defense(previous: float, dd: float, mode: str) -> float:
    """触发与恢复采用不同门槛，解除限制仅在下一次调仓时增加目标。"""
    if mode == "off":
        return 1.
    if mode == "standard":
        return .5 if dd >= .15 else 1. if dd <= .075 else previous
    for trigger, cap in ((.20, .25), (.15, .50), (.10, .75)):
        if dd >= trigger or (previous <= cap and dd > trigger - .05):
            return cap
    return 1.


def _allocate(data: Selection, strategy: Strategy, i: int,
              selected: np.ndarray, budget: float) -> np.ndarray:
    n = len(selected)
    cap = data.rules.position_cap
    if strategy.allocation == "equal":
        return np.full(n, min(cap, budget / n))
    if strategy.allocation == "rank":
        scale = np.arange(n, 0, -1, dtype=float)
    else:
        prices = data.close[i-20:i+1, selected]
        scale = 1. / np.maximum(.005, np.std(prices[1:] / prices[:-1] - 1, axis=0))
    # 单股触顶后，将余额按尚未触顶的相对权重分配；全部触顶则留现金。
    values = np.zeros(n)
    available = np.ones(n, dtype=bool)
    while available.any():
        free = max(0., budget - values[~available].sum())
        values[available] = free * scale[available] / scale[available].sum()
        clipped = available & (values > cap)
        if not clipped.any():
            break
        values[clipped] = cap
        available[clipped] = False
    return values


def _target(data: Selection, strategy: Strategy, i: int, rank: Ranking, held: np.ndarray,
            group: str, defense: float) -> tuple[np.ndarray, float]:
    goal = np.zeros(len(held))
    if not len(rank.indices):
        return goal, 0.
    budget = (1. if group in {"B", "G0"} else _market(data, i, rank, strategy.market) * defense)
    if group in {"B", "C"}:
        goal[rank.indices] = budget / len(rank.indices)
        return goal, budget
    ordered = rank.groups[""]
    n = min(strategy.max_positions, len(ordered))
    selected = ordered[:n]
    if strategy.retain:
        near = ordered[:n+strategy.retain]
        retained = np.r_[near[held[near]], ordered[~held[ordered]]][:n]
        # 缓冲只决定哪些旧仓继续入选，分配权重仍按当日真实排名。
        selected = ordered[np.isin(ordered, retained)]
    goal[selected] = _allocate(data, strategy, i, selected, budget)
    if group == "H":
        # 过滤发生在分配之后，拒绝的新仓份额留为现金，不改变已持仓的目标。
        goal[selected[~held[selected] & ~(data.timing[i, selected] > 0)]] = 0.
    return goal, budget


def _replay(data: Selection, strategy: Strategy, ranks: dict[int, Ranking], group: str,
            exits: np.ndarray | None, spy: np.ndarray, qqq: np.ndarray | None, *,
            trace: bool = False, cost_scale: float = 1.) -> tuple[dict, dict]:
    cfg = data.rules
    fund = cfg.initial_cash
    ledger = Ledger(data.symbols, initial_cash=fund, fee_rate=cfg.fee_rate * cost_scale,
                    slippage=cfg.slippage * cost_scale, trace=trace)
    days = data.days[data.start:]
    curve, plans, snapshots = [], [], []
    nav = np.full(len(days)+1, fund)
    peak = fund
    defense = 1.
    gross = turnover = max_weight = 0.
    frozen_days = breaches = 0
    active = group not in {"B", "C"}
    pending_cut = None
    for i in range(data.start-1, len(data.days)):
        k = i-data.start+1
        session = data.days[i]
        before = ledger.traded
        # 当日收盘和全天量只用于收盘估值与下一笔计划，不能倒推开盘是否成交。
        opening = data.open[i]
        if pending_cut is not None:
            # 昨收已经锁定减持比例。将剩余份额折算为开盘权重，避免无关股票因跳空被再平衡。
            fractions, reason = pending_cut
            prices = np.where(np.isfinite(opening) & (opening > 0), opening, ledger.last)
            amounts = ledger.shares * prices
            target = fractions * amounts / (ledger.cash + amounts.sum())
            ledger.plan(ledger.session, target, reason, slots=cfg.max_positions if active else None)
            pending_cut = None
        ledger.execute(session, opening)
        live = data.valid[i]
        close = np.where(live, data.close[i], np.nan)
        value = ledger.mark(session, close)
        peak = max(peak, value)
        drawdown = 1. - value / peak
        held = ledger.shares > 0
        position = ledger.shares * ledger.last / value
        exposure = float(position.sum())
        if k:
            gross += exposure
            max_weight = max(max_weight, float(position.max()))
            frozen_days += int(np.any(held & ~live))
            if trace:
                items = _positions(data, ledger, i, position)
                snapshots.append(dict(session=session, holdings=items, cash=ledger.cash, equity=value))
                breaches += int(len(items) > cfg.max_positions or position.max() > cfg.position_cap + 1e-9)

        rank = ranks.get(i)
        previous = defense
        if group not in {"B", "G0"}:
            defense = _defense(previous, drawdown, strategy.defense)
        cut = defense < previous
        blocked = exits[i] if active and exits is not None else None
        exiting = blocked is not None and np.any(held & blocked)
        if rank is not None or cut or exiting:
            if rank is not None:
                target, budget = _target(data, strategy, i, rank, held, group, defense)
            else:
                target, budget = position.copy(), exposure
            if blocked is not None:
                target[blocked] = 0.
            if cut:
                # 与调仓同日首次触发或升级时，单股和总敞口均只减不增。
                target = np.minimum(target, position * (defense / previous))
                budget = min(budget, exposure * (defense / previous))
            reason = ("回撤触发降仓" if cut else "持仓触发退出" if exiting else
                      "市场风险，目标空仓" if not budget else
                      "回撤保护，限制预算" if defense < 1. else
                      "按择时信号限制开仓" if group == "H" else "定期更新排名和风险预算")
            if trace:
                plan = _plan(data, i, target, rank, budget, reason)
                plan["defense_scale"] = defense
                plan["exit_symbols"] = ([data.symbols[j] for j in np.flatnonzero(held & blocked)]
                                        if exiting else [])
                plans.append(plan)
            if i < len(data.days)-1:
                if cut or rank is None:
                    fractions = np.divide(target, position, out=np.zeros_like(position), where=held)
                    pending_cut = fractions, reason
                else:
                    ledger.plan(session, target, reason, slots=cfg.max_positions if active else None)
        elif trace and i == len(data.days)-1:
            plans.append(_plan(data, i, position, None, exposure, "未到调仓日，延续份额", hold=True))

        if i == len(data.days)-1:
            value = ledger.settle(session, close)
        nav[k] = value
        if k:
            turnover += (ledger.traded - before) / nav[k-1]
            if trace:
                curve.append(dict(session=session, equity=value, cash=float(ledger.cash),
                                  drawdown=1. - value/peak, exposure=1. - float(ledger.cash)/value,
                                  spy=float(spy[k]), qqq=float(qqq[k]) if qqq is not None else None))
    if not np.isfinite(nav).all() or np.any(nav <= 0):
        raise RuntimeError("组合净值异常")
    metrics, folds = measure(nav, spy, days, cfg.folds)
    metrics.update(exposure=gross/len(days), turnover=float(turnover),
                   fee=ledger.fees, slippage=ledger.slippage, trades=ledger.trade_count,
                   cost=(ledger.fees+ledger.slippage)/fund, max_weight=max_weight,
                   frozen_days=frozen_days, unsettled=float(ledger.shares @ ledger.last),
                   zero_recovery_return=float(ledger.cash)/fund-1)
    if not trace:
        return metrics, {}
    return metrics, dict(curve=curve, snapshots=snapshots, holdings=snapshots[-1]["holdings"],
                         fills=ledger.fills, cancellations=ledger.cancellations, plans=plans, folds=folds,
                         risk=dict(breach_days=breaches, max_sector=None, unknown_days=0, max_unknown=0.))


def simulate(panel: Panel, strategy: Strategy, signals: pd.DataFrame | None = None, *,
             random_seed: int | None = None, offset: int = 0) -> dict:
    """仅固定池训练诊断。随机对照只替换个股排序，仍使用同一组账户与风控规则。"""
    if type(offset) is not int or not 0 <= offset < strategy.rebalance:
        raise ValueError("调仓偏移须为非负整数且小于调仓周期")
    if panel.members is not None or panel.sectors is not None:
        raise ValueError("本次组合探索仅支持固定股票池")
    if strategy.overlay and signals is None:
        raise ValueError("叠加择时需要已对齐的收盘信号")
    cfg = Rules(rebalance=strategy.rebalance, max_positions=strategy.max_positions,
                retain=strategy.retain)
    timing = signals if strategy.overlay else None
    scores = calculate(panel, strategy.formula) if random_seed is None else None
    data = Selection(panel, cfg, timing=timing, scores=scores)
    first = data.start-1
    dates = range(first + offset, len(data.days), cfg.rebalance)
    default = Selection(panel, cfg, timing=None, scores=None) if scores is not None else data
    matched = {i: default.rank(i) for i in dates}
    if random_seed is None:
        ranks = {i: data.rank(i) for i in dates}
    else:
        rng = np.random.default_rng(random_seed)
        ranks = {i: replace(r, groups={"": rng.permutation(r.indices)}) for i, r in matched.items()}
    exits = None
    if strategy.exit_formula is not None:
        result = calculate(panel, strategy.exit_formula).to_numpy(float)
        if np.any(np.isfinite(result) & (result != 0) & (result != 1)):
            raise ValueError("退出公式仅允许 0、1 或缺失")
        exits = (result == 1) & data.valid
    days = data.days[data.start:]
    spy = data.spy[first:] / data.spy[first] * cfg.initial_cash
    groups = {"SPY": measure(spy, spy, days, cfg.folds)[0]}
    limits = ["固定股票池诊断，缺少逐日行业或历史成分，存在幸存者偏差，禁止晋级"]
    qqq = None
    if data.qqq is not None:
        qqq = data.qqq[first:] / data.qqq[first] * cfg.initial_cash
        groups["QQQ"] = measure(qqq, spy, days, cfg.folds)[0]
    else:
        limits.append("QQQ 行情不足，省略风格对照")
    names = ["B", "C", "G0", "G"]
    if strategy.overlay:
        names.append("H")
    selected = names[-1]
    for group in names:
        groups[group], trace = _replay(data, strategy, ranks, group, exits, spy, qqq,
                                       trace=group == selected)
    metrics = groups[selected]
    if metrics["unsettled"] > 0:
        limits.append("期末存在未结算持仓，须同时检查零回收收益")
    stress = {label: _replay(data, strategy, ranks, selected, exits, spy, qqq, cost_scale=scale)[0]
              for label, scale in (("zero", 0.), ("double", 2.))}
    control = _replay(default, strategy, matched, "G", exits, spy, qqq)[0]
    return dict(protocol="portfolio-exploration-1", config=cfg.model_dump(), group=selected,
                strategy=strategy.model_dump(), random_seed=random_seed, offset=offset, eligible=False,
                sector_mode="fixed", metrics=metrics, groups=groups, attribution=effects(groups),
                matched_annual=control["annual"], stress=stress, limitations=limits, **trace)
