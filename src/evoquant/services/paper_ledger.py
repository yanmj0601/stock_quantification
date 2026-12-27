"""逐交易日模拟账本。先完成上次决策的开盘撮合，收盘后才能生成新指令。"""
from copy import deepcopy
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from math import isfinite

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from evoquant.strategies import Strategy


class Order(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    symbol: str
    quantity: int = Field(strict=True, ge=-10**10, le=10**10)
    reason: str = Field(min_length=1, max_length=300)


def money(value: float) -> float:
    return float(Decimal(str(value)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))


def instructions(spec: Strategy, result: list, positions: dict, lots: dict) -> list[dict]:
    orders = TypeAdapter(list[Order]).validate_python(result)
    seen = set()
    for order in orders:
        symbol, qty = order.symbol, order.quantity
        if symbol in seen or symbol not in spec.symbols or qty == 0:
            raise ValueError('指令代码重复、越界或数量为零')
        seen.add(symbol)
        owned = positions.get(symbol, {}).get('quantity', 0)
        if qty < -owned or (qty % lots[symbol] and qty != -owned):
            raise ValueError('指令超出持仓或不符合交易单位')
    return [item.model_dump() for item in orders]


def settle(spec: Strategy, session: str, previous: dict | None, bars: dict,
           lots: dict, allow_fills: bool) -> dict:
    """使用开盘价、可用现金和整手约束。普通指令当日未成交部分自动失效。"""
    prev = previous or {}
    cash = prev.get('cash', spec.capital)
    holdings = deepcopy(prev.get('positions', {}))
    orders = prev.get('orders', [])
    fills, notices = [], []
    realized = prev.get('realized', 0)
    for symbol, position in holdings.items():
        bar = bars[symbol]
        ratio, dividend = bar['split'] or 1, bar['dividend']
        if ratio != 1:
            shares = position['quantity'] * ratio
            if shares != int(shares):
                raise ValueError('拆股涉及零股，需核对结算方式')
            position['quantity'] = int(shares)
            notices.append(f'{symbol} 拆股比例 {ratio:g}，撤销旧指令')
        if dividend:
            amount = money(dividend * position['quantity'])
            cash = money(cash + amount)
            notices.append(f'{symbol} 模拟现金分红 {amount:.2f}')
    if not allow_fills and orders:
        notices.append('恢复前的交易时点已过，旧指令失效')
    for order in sorted(orders if allow_fills else [], key=lambda item: item['quantity']):
        symbol = order['symbol']
        bar = bars[symbol]
        buy = order['quantity'] > 0
        if (bar['suspended'] or bar['volume'] <= 0 or bar['split'] not in (0, 1)
                or (bar['limit_up'] if buy else bar['limit_down'])):
            notices.append(f'{symbol} 停牌、无量、涨跌停限制或拆股，指令失效')
            continue
        price, lot = bar['open'], lots[symbol]
        position = holdings.get(symbol, dict(quantity=0, basis=0, since=session))
        quantity = requested = abs(order['quantity'])
        rate = spec.fee_bps / 10_000
        if buy:
            quantity = min(quantity, int(cash / (price * (1 + rate)) / lot) * lot)
            while quantity and money(price * quantity) + money(price * quantity * rate) > cash + 1e-8:
                quantity -= lot
            if quantity < requested:
                notices.append(f'{symbol} 现金不足，剩余 {requested - quantity} 股失效')
            if not quantity:
                continue
        amount, fee = money(price * quantity), money(price * quantity * rate)
        profit = None
        if buy:
            cash = money(cash - amount - fee)
            position['basis'] = money(position['basis'] + amount + fee)
            position['quantity'] += quantity
            holdings[symbol] = position
        else:
            if quantity > position['quantity']:
                raise ValueError('卖出数量超出持仓')
            cost = money(position['basis'] * quantity / position['quantity'])
            profit = money(amount - fee - cost)
            realized = money(realized + profit)
            position['basis'] = money(position['basis'] - cost)
            position['quantity'] -= quantity
            cash = money(cash + amount - fee)
            if not position['quantity']:
                del holdings[symbol]
        fills.append(dict(session=session, decision=prev['session'], symbol=symbol,
                          side='buy' if buy else 'sell', quantity=quantity, price=price,
                          amount=amount, fee=fee, profit=profit, reason=order['reason']))
    for symbol, position in holdings.items():
        price = bars[symbol]['close']
        value = money(price * position['quantity'])
        position.update(close=price, value=value, profit=money(value - position['basis']),
                        cost=position['basis'] / position['quantity'],
                        days=(date.fromisoformat(session) - date.fromisoformat(position['since'])).days + 1)
    equity = money(cash + sum(pos['value'] for pos in holdings.values()))
    if not isfinite(equity) or equity <= 0 or cash < 0:
        raise ValueError('账户金额无效')
    last = prev.get('equity', spec.capital)
    benchmark = bars[spec.benchmark]
    base = prev.get('benchmark_close', benchmark['close'])
    relative = (benchmark['close'] + benchmark['dividend']) * (benchmark['split'] or 1) / base
    return dict(session=session, equity=equity, cash=cash, daily_pnl=money(equity - last),
                daily_return=equity / last - 1, realized=realized, positions=holdings,
                benchmark_close=benchmark['close'], benchmark=prev.get('benchmark', 1) * relative if prev else 1,
                orders=[], fills=fills, notices=notices, bars=bars)
