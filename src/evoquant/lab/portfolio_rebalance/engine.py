"""共享只读截面的调仓实验。各起点、成本和策略的现金、份额及保护状态完全独立。"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

import numpy as np
import pandas as pd

from ..data import Panel
from ..formula import calculate
from ..portfolio.engine import _plan, _positions
from ..portfolio.ledger import Ledger
from ..portfolio.metrics import measure
from ..portfolio.selection import Ranking, Rules, Selection
from ..portfolio_exploration.engine import _allocate, _defense, _market, _replay, _target
from .models import FORMULA, Rule


@dataclass
class _Intent:
    weights: np.ndarray
    reason: str
    owners: np.ndarray
    budget: float
    fixed: np.ndarray | None = None
    event: bool = False

    def execute(self, ledger: Ledger, rule: Rule, day: str, opening: np.ndarray) -> None:
        """未轮到的仓位锁定份额，在开盘才折算权重。冻结卖单继续占原批名额。"""
        live = np.isfinite(opening) & (opening > 0)
        target = self.weights
        if self.fixed is not None or self.event:
            amounts = ledger.shares * np.where(live, opening, ledger.last)
        if self.fixed is not None:
            fixed = self.fixed > 0
            target[fixed] = self.fixed[fixed] * amounts[fixed] / (ledger.cash + amounts.sum())
            remaining = max(0., self.budget - target[fixed].sum())
            requested = target[~fixed].sum()
            if requested > remaining:
                target[~fixed] *= remaining / requested
            # 固定仓恰好占满预算时，沿用账本的相对成交精度，避免舍入余量保留空名额。
            target[target < 1e-14] = 0.
        held = ledger.shares > 0
        frozen = held & ~live & (target == 0)
        if rule.batches > 1 and frozen.any():
            for batch in np.unique(self.owners[frozen]):
                same = self.owners == batch
                occupied = np.count_nonzero(same & held & ((target > 0) | frozen))
                available = max(0, rule.max_positions // rule.batches - occupied)
                new = np.flatnonzero(same & ~held & (target > 0) & live)
                denied = new[np.argsort(-target[new], kind="stable")[available:]]
                if ledger.trace:
                    for j in denied:
                        ledger.cancellations.append(dict(
                            session=day, signal_date=ledger.session, symbol=ledger.symbols[j],
                            reason="原批持仓冻结，名额不足", target_weight=float(target[j]),
                            filled_fraction=0.))
                target[denied] = 0.
        if self.event:
            # 替换只能花费该批本次可成交的净卖款，隔夜跳空、停牌及双边成本都在开盘折算。
            cost = ledger.fee_rate + ledger.slippage_rate
            incoming = ~held & live & (target > 0)
            outgoing = held & live & (target == 0)
            equity = ledger.cash + amounts.sum()
            for batch in np.unique(self.owners[incoming]):
                same = self.owners == batch
                new = same & incoming
                proceeds = amounts[same & outgoing].sum() * (1. - cost)
                needed = target[new].sum() * equity * (1. + cost)
                if needed > proceeds:
                    fraction = float(proceeds / needed)
                    if ledger.trace:
                        for j in np.flatnonzero(new):
                            ledger.cancellations.append(dict(
                                session=day, signal_date=ledger.session, symbol=ledger.symbols[j],
                                reason="当批实际卖出净款不足", target_weight=float(target[j]),
                                filled_fraction=fraction))
                    target[new] *= fraction
        ledger.plan(ledger.session, target, self.reason, slots=rule.max_positions)
        ledger.execute(day, opening)


class Book:
    """一次建立训练池所有交易日的截面。只按当前收盘日索引，不把后续排名送入决策。"""

    def __init__(self, panel: Panel):
        if panel.members is not None or panel.sectors is not None:
            raise ValueError("调仓研究仅支持固定股票池")
        self.data = data = Selection(panel, Rules(), timing=None, scores=calculate(panel, FORMULA))
        self.first = data.start - 1
        self.days = data.days[data.start:]
        self.ranks = {i: data.rank(i) for i in range(self.first, len(data.days))}
        self.places = np.zeros(data.close.shape, dtype=np.int32)
        for i, rank in self.ranks.items():
            ordered = rank.groups[""]
            self.places[i, ordered] = np.arange(1, len(ordered)+1)
        self.closes = np.where(data.valid, data.close, np.nan)
        self.trends = {}
        close = pd.DataFrame(self.closes)
        for n in (10, 20, 40, 60):
            self.trends[n] = self.closes >= close.rolling(n, min_periods=n).mean().to_numpy()
        self.spy = data.spy[self.first:] / data.spy[self.first] * data.rules.initial_cash
        self.qqq = None
        self.benchmarks = {"SPY": measure(self.spy, self.spy, self.days, data.rules.folds)[0]}
        if data.qqq is not None:
            self.qqq = data.qqq[self.first:] / data.qqq[self.first] * data.rules.initial_cash
            self.benchmarks["QQQ"] = measure(self.qqq, self.spy, self.days, data.rules.folds)[0]

    def replay(self, rule: Rule, offset: int, *, cost_scale: float = 1., trace: bool = False) -> dict:
        """偏移改变首次决策日，二十个起点的计分日历与基准完全相同。"""
        if type(offset) is not int or not 0 <= offset < 20:
            raise ValueError("调仓偏移必须为 0 到 19 的整数")
        if not isfinite(cost_scale) or cost_scale < 0:
            raise ValueError("成本倍数必须为有限非负数")
        if trace and rule.mode == "periodic" and rule.defense != "blended":
            dates = range(self.first + offset, len(self.data.days), rule.rebalance)
            metrics, detail = _replay(self.data, rule, {i: self.ranks[i] for i in dates}, "G",
                                      None, self.spy, self.qqq, trace=True, cost_scale=cost_scale)
        else:
            metrics, detail = self._account(rule, offset, cost_scale, trace)
        config = self.data.rules.model_dump()
        config.update(rebalance=rule.rebalance, retain=rule.retain)
        return dict(group="G", groups={**self.benchmarks, "G": metrics}, metrics=metrics,
                    config=config, offset=offset, cost_scale=cost_scale, strategy=rule.model_dump(),
                    sector_mode="fixed", eligible=False, research_only=True, **detail)

    def _rotate(self, rule: Rule, i: int, rank: Ranking, held: np.ndarray, owners: np.ndarray,
                position: np.ndarray, budget: float, batch: int | None) -> _Intent | None:
        """轮换当批或替换事件触发股。跨批资金统一核算，未轮换部分不因权重漂移换手。"""
        places = self.places[i]
        size = rule.max_positions // rule.batches
        buffered = (places > 0) & (places <= rule.max_positions + rule.retain)
        ordered = rank.groups[""]
        if batch is None:
            # 恢复交易后需要重新预热，尚无排名时不能直接判定发生了排名下跌。
            replace = held & (places > 0) & ~buffered
            if rule.trend_days:
                replace &= ~self.trends[rule.trend_days][i]
            if not replace.any():
                return None
            reason = "排名跌出缓冲区，按原批次替换"
        else:
            replace = held & (owners == batch)
            reason = f"轮换第 {batch+1} 批"
        fixed = held & ~replace
        target = np.zeros(len(held))
        fixed_value = position[fixed].sum()
        keep = min(1., budget / fixed_value) if fixed_value else 1.
        target[fixed] = position[fixed] * keep
        room = max(0., budget - target.sum())
        assigned = owners.copy()
        if batch is not None:
            # 先从该批保留缓冲区内的旧仓，再补入全池未持有的股票，最后按真实排名分配。
            existing = ordered[replace[ordered] & buffered[ordered]]
            chosen = np.r_[existing, ordered[~held[ordered]][:max(0, size-len(existing))]]
            chosen = chosen[np.argsort(places[chosen])]
            if len(chosen):
                target[chosen] = _allocate(self.data, rule, i, chosen, min(room, budget / rule.batches))
                assigned[chosen] = batch
        else:
            # 只使用卖出释放的额度。按换出前各批释放市值分摊，绝不挪用尚未启动的批次。
            released = position[replace].sum()
            available = ordered[~held[ordered]]
            start = 0
            for owner in np.unique(owners[replace]):
                old = replace & (owners == owner)
                chosen = available[start:start+np.count_nonzero(old)]
                start += len(chosen)
                if len(chosen) and released > 0:
                    amount = min(released, room) * position[old].sum() / released
                    target[chosen] = _allocate(self.data, rule, i, chosen, amount)
                    assigned[chosen] = owner
        return _Intent(target, reason, assigned, budget, fixed.astype(float) * keep, event=batch is None)

    def _account(self, rule: Rule, offset: int, cost: float, trace: bool) -> tuple[dict, dict]:
        data = self.data
        cfg = data.rules
        fund = cfg.initial_cash
        ledger = Ledger(data.symbols, initial_cash=fund, fee_rate=cfg.fee_rate * cost,
                        slippage=cfg.slippage * cost, trace=trace)
        curve, plans, snapshots = [], [], []
        nav = np.full(len(self.days)+1, fund)
        peak = fund
        gross = turnover = max_weight = 0.
        frozen_days = breaches = 0
        defense = standard = staged = 1.
        interval = rule.rebalance // rule.batches
        check = rule.mode in {"event", "hybrid"}
        owners = np.full(len(data.symbols), -1, dtype=np.int8)
        pending = None
        for i in range(self.first, len(data.days)):
            session = data.days[i]
            k = i - self.first
            before = ledger.traded
            if pending is not None:
                pending.execute(ledger, rule, session, data.open[i])
                owners = np.where(ledger.shares > 0, pending.owners, -1)
                pending = None
            close = self.closes[i]
            value = ledger.mark(session, close)
            peak = max(peak, value)
            drawdown = 1. - value / peak
            position = ledger.shares * ledger.last / value
            held = ledger.shares > 0
            exposure = float(position.sum())
            if k:
                gross += exposure
                max_weight = max(max_weight, float(position.max()))
                frozen_days += int(np.any(held & ~data.valid[i]))
                if trace:
                    items = _positions(data, ledger, i, position)
                    snapshots.append(dict(session=session, holdings=items, cash=ledger.cash, equity=value))
                    breaches += int(len(items) > rule.max_positions or position.max() > cfg.position_cap + 1e-9)

            previous = defense
            if rule.defense == "blended":
                standard = _defense(standard, drawdown, "standard")
                staged = _defense(staged, drawdown, "staged")
                defense = (standard + staged) / 2
            else:
                defense = _defense(defense, drawdown, rule.defense)
            cut = defense < previous
            elapsed = k - offset
            scheduled = elapsed >= 0 and elapsed % interval == 0
            review = check and elapsed > 0 and elapsed % rule.review == 0 and not scheduled
            rank = self.ranks[i] if scheduled or review else None
            if scheduled and rule.batches == 1:
                target, budget = _target(data, rule, i, rank, held, "G", defense)
                pending = _Intent(target, "定期更新排名和风险预算", np.zeros_like(owners), budget)
            elif scheduled or review:
                batch = (elapsed // interval) % rule.batches if scheduled else None
                budget = _market(data, i, rank, rule.market) * defense
                pending = self._rotate(rule, i, rank, held, owners, position, budget, batch)
            if cut:
                # 风险升级当日优先卖出，按原份额锁定缩减比例，杜绝低仓位时反向加仓。
                target = position * (defense / previous)
                budget = exposure * (defense / previous)
                if pending is not None:
                    target = np.minimum(pending.weights, target)
                    budget = min(pending.budget, budget)
                fractions = np.divide(target, position, out=np.zeros_like(position), where=held)
                pending = _Intent(target, "回撤触发降仓", owners, budget, fractions)
            if trace and pending is not None:
                plan = _plan(data, i, pending.weights, rank, pending.budget, pending.reason)
                plan.update(defense_scale=defense, exit_symbols=[])
                plans.append(plan)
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
                                      spy=float(self.spy[k]),
                                      qqq=float(self.qqq[k]) if self.qqq is not None else None))
        if not np.isfinite(nav).all() or np.any(nav <= 0):
            raise RuntimeError("组合净值异常")
        metrics, folds = measure(nav, self.spy, self.days, cfg.folds)
        metrics.update(exposure=gross/len(self.days), turnover=float(turnover),
                       fee=ledger.fees, slippage=ledger.slippage, trades=ledger.trade_count,
                       cost=(ledger.fees+ledger.slippage)/fund, max_weight=max_weight,
                       frozen_days=frozen_days, unsettled=float(ledger.shares @ ledger.last),
                       zero_recovery_return=float(ledger.cash)/fund-1)
        detail = dict(folds=folds)
        if trace:
            detail.update(curve=curve, snapshots=snapshots, holdings=snapshots[-1]["holdings"],
                          fills=ledger.fills, cancellations=ledger.cancellations, plans=plans,
                          risk=dict(breach_days=breaches, max_sector=None, unknown_days=0, max_unknown=0.))
        return metrics, detail
