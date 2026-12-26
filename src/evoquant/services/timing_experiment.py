"""择时策略离线回测，每只股票独立记账，数据缺口不提前清仓。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from math import isfinite
from random import Random
from typing import Callable, Mapping

BORROW_RATE = 0.08


@dataclass(frozen=True)
class DailyBar:
    session: date
    open: float
    high: float
    low: float
    close: float
    volume: float = 0


def tradable(bar: DailyBar) -> bool:
    """仅在成交回放和收盘后判定可用性，不用次日成交量筛选信号。"""
    return isfinite(bar.volume) and bar.volume > 0


@dataclass(frozen=True)
class TimingContext:
    session: date
    history: Mapping[str, tuple[DailyBar, ...]]
    positions: Mapping[str, float]
    equity: Mapping[str, float]


def split_symbols(symbols: list[str], seed: int) -> dict[str, list[str]]:
    """按股票固定划分，验证集约占 5%。"""
    unique = sorted(set(symbols))
    if len(unique) < 2:
        raise ValueError('至少需要两只股票才能划分训练集和验证集')
    count = min(len(unique) - 1, max(1, round(len(unique) * 0.05)))
    selected = set(Random(seed).sample(unique, count))
    return {'train': [symbol for symbol in unique if symbol not in selected],
            'validation': [symbol for symbol in unique if symbol in selected]}


@dataclass
class Account:
    cash: float
    quantity: float = 0.0
    borrow_fee: float = 0.0
    trading_fee: float = 0.0

    def value(self, price: float) -> float:
        return self.cash + self.quantity * price

    def rebalance(self, price: float, weight: float, fee_rate: float) -> tuple[float, float]:
        equity = self.value(price)
        target = weight * max(equity, 0) / price
        # 费用扣除后仍使目标权重以成交后的净值为分母。
        if weight and equity > 0:
            direction = 1 if target >= self.quantity else -1
            target = weight * (equity + direction * fee_rate * self.quantity * price) / (
                price * (1 + direction * fee_rate * weight)
            )
        change = target - self.quantity
        fee = abs(change * price) * fee_rate
        self.cash -= change * price + fee
        self.quantity = target
        self.trading_fee += fee
        return change, fee


def replay_block(
    sessions: list[date],
    bars: Mapping[str, Mapping[date, DailyBar]],
    decide: Callable[[TimingContext], Mapping[str, float | Mapping[str, float]]],
    *,
    initial_cash: float = 100_000,
    fee_rate: float = 0.001,
    borrow_rate: float = BORROW_RATE,
    keep_open: bool = False,
    split_gaps: bool = False,
    include_history: bool = True,
) -> dict:
    """策略收盘决策，下次开盘成交，回测末日平仓，发布时保留未平仓头寸。"""
    if not isfinite(initial_cash) or initial_cash <= 0 or not 0 <= fee_rate < 1 or not 0 <= borrow_rate < 1:
        raise ValueError('本金或费率无效')
    if not sessions or sessions != sorted(set(sessions)):
        raise ValueError('区段日期必须唯一且按时间排序')
    accounts = {symbol: Account(initial_cash) for symbol in bars}
    histories: dict[str, list[DailyBar]] = {symbol: [] for symbol in bars}
    curves = {symbol: [initial_cash] for symbol in bars}
    points: dict[str, list[dict]] = {symbol: [] for symbol in bars}
    missing = dict.fromkeys(bars, 0)
    pending: dict[str, tuple[float, str]] = {}
    cancelled = dict.fromkeys(bars, 0)

    def execute(symbol: str, day: date, price: float, weight: float, forced: bool, reason: str = '前一交易日策略目标仓位') -> None:
        account = accounts[symbol]
        change, fee = account.rebalance(price, weight, fee_rate)
        if abs(change) > 1e-10:
            points[symbol].append(dict(session=day.isoformat(), price=price,
                side='buy' if change > 0 else 'sell', kind='fill', quantity=abs(change),
                target_weight=weight, fee=fee, forced=forced,
                signalSession=None if forced else sessions[index - 1].isoformat(),
                reason='评估期末收盘结算' if forced else reason))

    spans = {symbol: [] for symbol in bars}
    for index, day in enumerate(sessions):
        active = {}
        for symbol, rows in bars.items():
            bar = rows.get(day)
            account = accounts[symbol]
            history = histories[symbol]
            if index and account.quantity < 0 and history:
                fee = -account.quantity * history[-1].close * borrow_rate * (day - sessions[index - 1]).days / 365
                account.cash -= fee
                account.borrow_fee += fee
            if bar is not None and tradable(bar):
                if split_gaps:
                    if not index or not history or history[-1].session != sessions[index-1]:
                        history.clear()
                        spans[symbol].append([day.isoformat(), day.isoformat()])
                    spans[symbol][-1][1] = day.isoformat()
                if symbol in pending:
                    weight, reason = pending[symbol]
                    execute(symbol, day, bar.open, weight, False, reason)
                history.append(bar)
                if index == len(sessions)-1 and not keep_open:
                    execute(symbol, day, bar.close, 0.0, True)
                else:
                    active[symbol] = bar
            else:
                # 未成交委托当日撤销。已有持仓不能按昨日收盘倒签卖出。
                if symbol in pending:
                    cancelled[symbol] += 1
                if history:
                    missing[symbol] += 1
            curves[symbol].append(account.value(history[-1].close) if history else initial_cash)
        if (not active and include_history) or (index == len(sessions) - 1 and not keep_open):
            pending = {}
            continue
        context = TimingContext(
            # 已预计算信号的模型只需仓位，避免逐日复制十年全量历史。
            day, {symbol: tuple(rows) for symbol, rows in histories.items() if rows} if include_history else {},
            {symbol: account.quantity * histories[symbol][-1].close / curves[symbol][-1]
             if histories[symbol] and curves[symbol][-1] > 0 else 0 for symbol, account in accounts.items()},
            {symbol: curve[-1] for symbol, curve in curves.items()},
        )
        pending = {}
        for symbol, decision in decide(context).items():
            details = decision if isinstance(decision, Mapping) else {'weight': decision}
            weight = details.get('weight')
            score = details.get('score')
            if (symbol not in accounts or not isinstance(weight, (int, float)) or not -1 <= weight <= 1
                    or (score is not None and (not isinstance(score, (int, float)) or not isfinite(score)))):
                raise ValueError('策略必须返回区段内标的、[-1, 1] 权重及可选有限分数')
            if symbol not in active:
                continue
            reason = details.get('reason', '前一交易日策略目标仓位')
            if not isinstance(reason, str):
                raise ValueError('策略成交原因必须为文本')
            pending[symbol] = (weight, reason)

    results = {}
    for symbol, account in accounts.items():
        peak = initial_cash
        drawdown = 0.0
        for equity in curves[symbol]:
            peak = max(peak, equity)
            drawdown = max(drawdown, 1 - equity / peak)
        results[symbol] = dict(net_return=curves[symbol][-1] / initial_cash - 1,
            max_drawdown=drawdown, ending_cash=account.cash, borrow_fee=account.borrow_fee,
            trading_fee=account.trading_fee, missing_sessions=missing[symbol],
            cancelled_orders=cancelled[symbol], ending_quantity=account.quantity, equity=curves[symbol], points=points[symbol])
        if split_gaps:
            results[symbol]['spans'] = spans[symbol]
    return dict(start=sessions[0].isoformat(), end=sessions[-1].isoformat(),
                sessions=len(sessions), session_dates=[day.isoformat() for day in sessions], excluded_symbols=[], symbols=results)
