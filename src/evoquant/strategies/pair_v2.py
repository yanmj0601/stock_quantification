"""双股再平衡示例。只使用当日收盘时已经可知的账户和价格。"""


def decide(context: dict) -> list[dict]:
    orders = []
    for symbol, bar in context['bars'].items():
        # 仓位和委托股数要与账本中的原价、实际股数同口径，历史信号序列可能已复权。
        price = bar['close']
        shares = context['shares'].get(symbol, 0)
        weight = shares * price / context['equity']
        if abs(weight - 0.45) > 0.05:
            lot = context['lots'][symbol]
            target = int(context['equity'] * 0.45 / price / lot) * lot
            if target != shares:
                orders.append(dict(symbol=symbol, quantity=target - shares,
                                   reason=f'当前仓位 {weight:.1%}，调至目标 45%'))
    return orders
