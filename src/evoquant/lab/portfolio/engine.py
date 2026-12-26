"""各对照组共用可见截面和交易日，各自用独立现金账户执行。"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .ledger import Ledger
from .metrics import effects, measure
from .selection import MarketPanel, Ranking, Rules, Selection


def _positions(data: Selection, ledger: Ledger, i: int, weights: np.ndarray) -> list[dict]:
    return [dict(symbol=data.symbols[j],
                 sector=(data.sectors[i, j] or None) if data.sectors is not None else None,
                 shares=float(ledger.shares[j]), price=float(ledger.last[j]),
                 value=float(ledger.shares[j]*ledger.last[j]), weight=float(weights[j]),
                 frozen=not bool(data.valid[i, j]))
            for j in np.flatnonzero(ledger.shares)]


def _plan(data: Selection, i: int, target: np.ndarray, rank: Ranking | None, budget: float,
          reason: str, *, hold: bool = False) -> dict:
    weights = {data.symbols[j]: float(target[j]) for j in np.flatnonzero(target)}
    timing_coverage = None
    if data.timing is not None and rank is not None and len(rank.indices):
        timing_coverage = float(np.isfinite(data.timing[i, rank.indices]).mean())
    return dict(session=data.days[i], weights=weights, action="hold" if hold else "rebalance",
                reason=reason, budget=budget, cash_weight=max(0., 1.-float(target.sum())),
                industries=rank.leaders if rank and rank.historical else [],
                eligible_count=len(rank.indices) if rank else None,
                selected_fraction=(len(weights)/len(rank.indices) if rank and len(rank.indices) else None),
                breadth=rank.breadth if rank else None, vix=float(data.vix[i]),
                coverage=rank.coverage if rank else None, timing_coverage=timing_coverage)


def _replay(data: Selection, ranks: dict[int, Ranking], group: str, spy: np.ndarray,
            qqq: np.ndarray | None, *, trace: bool = False,
            cost_scale: float = 1.) -> tuple[dict, dict]:
    cfg = data.rules
    fund = cfg.initial_cash
    ledger = Ledger(data.symbols, initial_cash=fund, fee_rate=cfg.fee_rate*cost_scale,
                    slippage=cfg.slippage*cost_scale, trace=trace)
    curve, plans, snapshots = [], [], []
    days = data.days[data.start:]
    nav = np.full(len(days)+1, fund)
    risk = False
    pending_cut = None
    peak = fund
    gross = turnover = max_weight = max_unknown = max_sector = 0.
    unknown_days = frozen_days = breaches = 0
    for i in range(data.start-1, len(data.days)):
        k = i-data.start+1
        session = data.days[i]
        live = data.valid[i]
        before = ledger.traded
        if pending_cut is not None:
            # 昨收锁定保留份额的比例，次开按实际市值换算，避免跳空让减仓变成补仓。
            fractions, reason = pending_cut
            amounts = ledger.shares * np.where(live, data.open[i], ledger.last)
            target = fractions * amounts / (ledger.cash + amounts.sum())
            ledger.plan(ledger.session, target, reason, buy_cap=0.)
            pending_cut = None
        if ledger.pending:
            ledger.execute(session, np.where(live, data.open[i], np.nan))
        close = np.where(live, data.close[i], np.nan)
        value = ledger.mark(session, close)
        peak = max(peak, value)
        drawdown = 1 - value / peak
        position = ledger.shares * ledger.last / value
        exposure = float(position.sum())
        if k:
            gross += exposure
            max_weight = max(max_weight, float(position.max()))
            frozen_days += int(np.any((ledger.shares > 0) & ~live))
            if trace:
                items = _positions(data, ledger, i, position)
                snapshots.append(dict(session=session, holdings=items, cash=ledger.cash, equity=value))
                if data.sectors is not None:
                    sector_weights = {}
                    for item in items:
                        sector = item["sector"]
                        sector_weights[sector] = sector_weights.get(sector, 0.) + item["weight"]
                    unknown = sector_weights.pop(None, 0.)
                    unknown_days += int(unknown > 0)
                    max_unknown = max(max_unknown, unknown)
                    max_sector = max(max_sector, max(sector_weights.values(), default=0.))
                breaches += int(len(items) > cfg.max_positions or position.max() > cfg.position_cap+1e-9
                                or (data.sectors is not None and
                                    max(sector_weights.values(), default=0.) > cfg.sector_cap+1e-9))

        rank = ranks.get(i)
        previous_risk = risk
        if cfg.dynamic and group not in {"B", "G0"}:
            if drawdown >= cfg.drawdown_trigger:
                risk = True
            elif drawdown <= cfg.drawdown_trigger / 2:
                risk = False
        cut = risk and not previous_risk
        if rank is not None or cut:
            if rank is None:
                target, budget = position, exposure
                reason = "账户回撤触发，减半风险仓位"
            else:
                target, budget = data.weights(rank, group, ledger.shares > 0, i, risk)
                reason = ("行业资料不足，暂停风险" if rank.blocked else
                          "回撤控制，缩减预算" if risk else
                          "市场风险，目标空仓" if not budget else
                          "按择时信号限制开仓" if group == "H" else "定期更新排名和风险预算")
            if cut:
                # 首次保护优先于定期调仓，同时保留调仓要求的清仓或更低目标。
                target = np.minimum(target, position * .5)
                budget = min(budget, exposure * .5)
            if trace:
                plans.append(_plan(data, i, target, rank, budget, reason))
            if cut:
                fractions = np.divide(target, position, out=np.zeros_like(position), where=position > 0)
                pending_cut = fractions, reason
            elif i < len(data.days)-1:
                active = group in {"G0", "G", "H", "F"}
                industry = group not in {"B", "C"} and data.sectors is not None
                ledger.plan(session, target, reason, slots=cfg.max_positions if active else None,
                            sectors=data.sectors[i] if industry else None,
                            sector_cap=cfg.sector_cap, buy_cap=cfg.buy_cap)
        elif trace and i == len(data.days)-1:
            plans.append(_plan(data, i, position, None, exposure, "未到调仓日，延续份额", hold=True))

        if i == len(data.days)-1:
            value = ledger.settle(session, close)
        nav[k] = value
        if k:
            turnover += (ledger.traded-before)/nav[k-1]
            if trace:
                curve.append(dict(session=session, equity=value, cash=float(ledger.cash),
                                  drawdown=1.-value/peak, exposure=1.-float(ledger.cash)/value,
                                  spy=float(spy[k]), qqq=float(qqq[k]) if qqq is not None else None))
    if not np.isfinite(nav).all() or np.any(nav <= 0):
        raise RuntimeError("组合净值异常")
    metrics, folds = measure(nav, spy, days, cfg.folds)
    unsettled = float(ledger.shares @ ledger.last)
    metrics.update(exposure=gross/len(days), turnover=float(turnover),
                   fee=ledger.fees, slippage=ledger.slippage,
                   cost=(ledger.fees+ledger.slippage)/fund, trades=ledger.trade_count,
                   max_weight=max_weight, frozen_days=frozen_days, unsettled=unsettled,
                   zero_recovery_return=float(ledger.cash)/fund-1)
    if trace:
        info = dict(curve=curve, snapshots=snapshots, holdings=snapshots[-1]["holdings"],
                    fills=ledger.fills, cancellations=ledger.cancellations, plans=plans, folds=folds,
                    risk=dict(breach_days=breaches, max_sector=max_sector if data.sectors is not None else None,
                              unknown_days=unknown_days, max_unknown=max_unknown))
    else:
        info = {}
    return metrics, info


def run(panel: MarketPanel, config: dict | Rules | None = None, timing: pd.DataFrame | None = None,
        *, scores: pd.DataFrame | None = None) -> dict:
    """不读取文件或后验标签。输入 VIX 应已滞后一日，行业与成员按可知日对齐。"""
    cfg = Rules.model_validate({} if config is None else config)
    data = Selection(panel, cfg, timing=timing, scores=scores)
    first = data.start-1
    ranks = {i: data.rank(i) for i in range(first, len(data.days), cfg.rebalance)}
    spy = data.spy[first:] / data.spy[first] * cfg.initial_cash
    qqq = None if data.qqq is None else data.qqq[first:] / data.qqq[first] * cfg.initial_cash
    days = data.days[data.start:]
    groups = {"SPY": measure(spy, spy, days, cfg.folds)[0]}
    limits = []
    if qqq is None:
        limits.append("QQQ 行情不足，省略风格对照")
    else:
        groups["QQQ"] = measure(qqq, spy, days, cfg.folds)[0]
    historical = data.sectors is not None
    if not historical:
        limits.append("固定股票池诊断，缺少逐日行业或历史成分，存在幸存者偏差")
    insufficient = sum(rank.blocked for rank in ranks.values())
    if insufficient:
        limits.append(f"{insufficient} 个调仓日行业覆盖或有效行业数量不足")
    names = ["B", "C", "G0", "G"]
    if historical:
        names.extend(["D", "E", "F"])
    if timing is not None:
        names.append("H")
    selected = "H" if timing is not None else "G"
    trace = {}
    for group in names:
        if not cfg.dynamic and group in {"C", "G0"}:
            continue
        groups[group], detail = _replay(data, ranks, group, spy, qqq, trace=group == selected)
        if detail:
            trace = detail
    if not cfg.dynamic:
        groups.update(C=groups["B"], G0=groups["G"])
    metrics = groups[selected]
    stress = {name: _replay(data, ranks, selected, spy, qqq, cost_scale=multiple)[0]
              for name, multiple in [("zero", 0.), ("double", 2.)]}
    if metrics["unsettled"] > 0:
        limits.append("期末存在未结算持仓，须同时检查零回收收益")
    if trace["risk"]["unknown_days"]:
        limits.append("历史持仓存在未分类资产")
    eligible = bool(historical and not insufficient and not metrics["unsettled"]
                    and not trace["risk"]["unknown_days"] and metrics["exposure"] > 0)
    return dict(protocol="portfolio-1", config=cfg.model_dump(), group=selected,
                sector_mode="historical" if historical else "fixed", eligible=eligible,
                metrics=metrics, groups=groups, attribution=effects(groups), stress=stress,
                limitations=limits, **trace)
