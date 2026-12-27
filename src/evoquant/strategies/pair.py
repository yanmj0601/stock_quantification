"""双股再平衡示例。只使用当日收盘时已经可知的账户和价格。"""


def decide(context: dict) -> list[dict]:
    orders = []
    for symbol, history in context['history'].items():
        price = history[-1]['close']
        shares = context['shares'].get(symbol, 0)
        weight = shares * price / context['equity']
        if abs(weight - 0.45) > 0.05:
            lot = context['lots'][symbol]
            target = int(context['equity'] * 0.45 / price / lot) * lot
            if target != shares:
                orders.append(dict(symbol=symbol, quantity=target - shares,
                                   reason=f'当前仓位 {weight:.1%}，调至目标 45%'))
    return orders
