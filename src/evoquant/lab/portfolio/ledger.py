"""只做多的单资金账本。用复权份额核算，手续费和滑点各扣一次。"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

Vector = Sequence[float] | np.ndarray


@dataclass(frozen=True)
class Order:
    session: str
    weights: np.ndarray
    reason: str
    slots: int
    sectors: np.ndarray | None
    sector_cap: float
    buy_cap: float

    def reserve(self, buys: np.ndarray, held: np.ndarray, equity: float,
                symbols: tuple[str, ...]) -> None:
        """价格跳空或无法卖出会占用原定行业额度和名额，预留后再按现金缩单。"""
        if self.sectors is not None:
            if np.any((held > 0) & (self.sectors == "")):
                buys.fill(0.)
                return
            for name in set(self.sectors[buys > 0]):
                mask = self.sectors == name
                room = max(0., self.sector_cap * equity - held[mask].sum())
                buys[mask] *= min(1., room / buys[mask].sum()) if name else 0.
        available = max(0, self.slots - np.count_nonzero(held))
        new = np.flatnonzero((buys > 0) & (held == 0))
        if len(new) > available:
            order = sorted(new, key=lambda j: (-buys[j], symbols[j]))
            buys[order[available:]] = 0.


class Ledger:
    def __init__(self, symbols: Sequence[str], *, initial_cash: float, fee_rate: float,
                 slippage: float, trace: bool = True) -> None:
        if not (0 < initial_cash < np.inf and fee_rate >= 0 and slippage >= 0
                and fee_rate + slippage < 1):
            raise ValueError("资金或交易成本无效")
        if len(set(symbols)) != len(symbols) or not len(symbols):
            raise ValueError("股票池为空或含重复代码")
        self.symbols = tuple(symbols)
        self.shares = np.zeros(len(symbols))
        self.last = np.ones(len(symbols))
        self.cash = float(initial_cash)
        self.fee_rate = fee_rate
        self.slippage_rate = slippage
        self.fees = self.slippage = self.traded = 0.
        self.trade_count = 0
        self.trace = trace
        self.pending: Order | None = None
        self.fills: list[dict] = []
        self.cancellations: list[dict] = []
        self.session = ""

    def mark(self, session: str, closing: Vector) -> float:
        """无行情的仓位按最后可见价格计，恢复交易后直接承担价差。"""
        prices = np.asarray(closing, dtype=float)
        self.last = np.where(np.isfinite(prices) & (prices > 0), prices, self.last)
        self.session = session
        return self.cash + float(self.shares @ self.last)

    def plan(self, session: str, weights: Vector, reason: str, *, slots: int | None = None,
             sectors: Sequence[str] | None = None, sector_cap: float = 1.,
             buy_cap: float = 1.) -> None:
        target = np.asarray(weights, dtype=float)
        if (target.shape != self.shares.shape or not np.isfinite(target).all()
                or np.any(target < 0.) or target.sum() > 1 + 1e-10):
            raise ValueError("目标仓位须与股票池对齐、非负且总和不超过 1")
        if session != self.session or self.pending is not None:
            raise ValueError("只能在当日估值后提交一次调仓")
        if (not 0 <= buy_cap <= 1 or not 0 < sector_cap <= 1 or
                (sectors is not None and len(sectors) != len(self.shares)) or
                (slots is not None and slots <= 0)):
            raise ValueError("委托约束有误")
        self.pending = Order(session, target.copy(), reason, slots or len(self.shares),
                             None if sectors is None else np.array(sectors, dtype=object),
                             sector_cap, buy_cap)

    def _fill(self, session: str, signal_date: str, prices: np.ndarray, amounts: np.ndarray,
              side: str, reason: str, *, forced: bool = False) -> None:
        total = float(amounts.sum())
        if total <= 0.:
            return
        self.traded += total
        self.slippage += total * self.slippage_rate
        self.fees += total * self.fee_rate
        direction = 1 if side == "buy" else -1
        self.cash -= direction * total + total * self.fee_rate + total * self.slippage_rate
        self.shares += direction * amounts / prices
        self.trade_count += int(np.count_nonzero(amounts))
        if self.trace:
            for j in np.flatnonzero(amounts):
                value = float(amounts[j])
                self.fills.append(dict(session=session, signal_date=signal_date, side=side,
                                       symbol=self.symbols[j], reason=reason, forced=forced,
                                       shares=value / float(prices[j]), price=float(prices[j]),
                                       fee=value * self.fee_rate, slippage=value * self.slippage_rate))

    def execute(self, session: str, opening: Vector) -> None:
        """次交易日一次性发单，缺线撤单。先卖后买，冻结金额占用目标预算。"""
        if self.pending is None:
            return
        order = self.pending
        signal_date, target, reason = order.session, order.weights, order.reason
        if session <= signal_date:
            raise ValueError("成交日应晚于信号日")
        self.pending = None
        opening = np.asarray(opening, dtype=float)
        live = np.isfinite(opening) & (opening > 0)
        prices = np.where(live, opening, self.last)
        value = self.shares * prices
        equity = self.cash + value.sum()
        delta = target * equity - value
        delta[np.abs(delta) < equity * 1e-14] = 0.
        if self.trace:
            for j in np.flatnonzero(~live & (delta != 0)):
                self.cancellations.append(dict(session=session, signal_date=signal_date,
                                               symbol=self.symbols[j], reason="无可成交开盘价",
                                               target_weight=float(target[j])))
        sales = np.where(live & (delta < 0), -delta, 0.)
        self._fill(session, signal_date, prices, sales, "sell", reason)
        self.shares[live & (target == 0)] = 0.
        buys = np.where(live & (delta > 0), delta, 0.)
        if buys.any():
            requested = buys.copy()
            held = self.shares * prices
            order.reserve(buys, held, equity, self.symbols)
            budget = min(equity * order.buy_cap, max(0., equity * target.sum() - held.sum()))
            available = self.cash / (1 + self.fee_rate + self.slippage_rate)
            total = buys.sum()
            buys *= min(1., available / total, budget / total) if total else 0.
            if self.trace:
                for j in np.flatnonzero(buys < requested * (1-1e-10)):
                    self.cancellations.append(dict(session=session, signal_date=signal_date,
                                                   symbol=self.symbols[j], reason="现金或风险预算不足",
                                                   target_weight=float(target[j]),
                                                   filled_fraction=float(buys[j]/requested[j])))
            self._fill(session, signal_date, prices, buys, "buy", reason)
        if self.cash < -1e-9 * equity or np.any(self.shares < 0):
            raise RuntimeError("组合现金或持仓为负")
        self.cash = max(0., self.cash)

    def settle(self, session: str, closing: Vector) -> float:
        """仅在全窗口最后收盘结算，有缺口的持仓计入未结算风险。"""
        prices = np.asarray(closing, dtype=float)
        live = np.isfinite(prices) & (prices > 0)
        self._fill(session, session, np.where(live, prices, self.last),
                   np.where(live, self.shares * prices, 0.), "sell", "期末结算", forced=True)
        self.shares[live] = 0.
        return self.cash + float(self.shares @ self.last)
