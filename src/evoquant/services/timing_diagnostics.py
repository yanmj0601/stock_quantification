"""仅在冻结后汇总成交后收益差和不利波动，禁止参与选优。"""
from collections import defaultdict
from datetime import date
from statistics import fmean

from evoquant.services.timing_experiment import tradable

HORIZON_WEIGHTS = {1: .10, 3: .30, 5: .40, 10: .20}
HORIZONS = tuple(HORIZON_WEIGHTS)


def signal_diagnostics(block: dict, bars: dict, fee_rate: float, borrow_rate: float) -> list[dict]:
    sessions = [date.fromisoformat(day) for day in block['session_dates']]
    indices = {day.isoformat(): index for index, day in enumerate(sessions)}
    groups = defaultdict(list)
    for symbol, result in block['symbols'].items():
        previous = 0
        rows = bars[symbol]
        for point in result['points']:
            target = point['target_weight']
            direction = 1 if target > 0 else -1 if target < 0 else 0
            legs = []
            if previous and direction != previous:
                legs.append(('exit', previous))
            if direction and direction != previous:
                legs.append(('entry', direction))
            previous = direction
            if point['forced'] or not legs:
                continue
            idx = indices[point['session']]
            price = point['price']
            for horizon in HORIZONS:
                days = sessions[idx:idx+horizon]
                if len(days) != horizon or any(day not in rows or not tradable(rows[day]) for day in days):
                    continue
                future = [rows[day] for day in days]
                for action, side in legs:
                    move = side * (future[-1].close / price - 1)
                    carry = borrow_rate * (days[-1]-days[0]).days / 365 if side < 0 else 0
                    if action == 'entry':
                        net = move - carry - fee_rate*(1+future[-1].close/price)
                        adverse = max(0, max(1-bar.low/price if side > 0 else bar.high/price-1 for bar in future))
                    else:
                        net = -move + carry + fee_rate*(future[-1].close/price-1)
                        adverse = max(0, max(bar.high/price-1 if side > 0 else 1-bar.low/price for bar in future))
                    groups[action, side, horizon].append((net, adverse))
    return [dict(action=action, direction='long' if side > 0 else 'short', horizon=horizon,
                 count=len(samples), mean_net=fmean(row[0] for row in samples),
                 mean_adverse=fmean(row[1] for row in samples))
            for (action, side, horizon), samples in sorted(groups.items())]
