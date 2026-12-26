"""只对已回放的成交打分。未来窗口不回传给决策，片段边界截断观测。"""
from collections import defaultdict
from math import tanh
from statistics import fmean

from evoquant.services.timing_diagnostics import HORIZON_WEIGHTS


def unit(value: float, scale: float = 1.) -> float:
    return .5 + .5*tanh(value/scale)


def adverse_credit(loss: float) -> float:
    """不利波动以成交前 ATR 表示，锚点之间线性插值。"""
    if loss <= .5:
        return 1.
    for start, end, a, b in ((.5, 1., 1., .8), (1., 2., .8, .5), (2., 3., .5, .2), (3., 4., .2, 0.)):
        if loss <= end:
            return a + (b-a)*(loss-start)/(end-start)
    return 0.


def first_hit(path: list, price: float, atr: float) -> float:
    for row in path:
        up, down = row[2] >= price+2*atr, row[3] <= price-atr
        if up or down:
            return .5 if up and down else float(up)
    return .5


def position_credit(history: list, price: float, atr: float) -> float:
    """用成交前的均线结构划分可容忍的追高距离。"""
    lag = (price-min(row[3] for row in history[-10:]))/atr
    closes = [row[4] for row in history]
    allowance = 1.
    if len(closes) >= 50:
        fast, slow = fmean(closes[-20:]), fmean(closes)
        if fast > slow and closes[-1] >= fast:
            allowance = 4. if closes[-1] > max(row[2] for row in history[-21:-1]) else 2.
        elif fast < slow and closes[-1] >= fmean(closes[-10:]):
            allowance = 1.5
    return unit(allowance-lag, 2.)


class Observations:
    def __init__(self) -> None:
        self.totals = defaultdict(float)
        self.weights = defaultdict(float)
        self.counts = defaultdict(int)
        self.dates = defaultdict(float)

    def add(self, key: str, value: float, weight: float) -> None:
        self.totals[key] += value*weight
        self.weights[key] += weight
        self.counts[key] += 1

    def mean(self, key: str, default: float = .5) -> float:
        return self.totals[key]/self.weights[key] if self.weights[key] else default

    def observe(self, day: str, path: list, price: float, atr: float,
                fee: float, size: float, sign: int) -> None:
        self.dates[day] += size
        for n in HORIZON_WEIGHTS:
            if len(path) >= n:
                end = path[n-1][4]
                move = (sign*(end-price) - fee*(end+price))/atr
                self.add(str(n), max(-3., min(3., move)), size)

    def summary(self) -> dict:
        horizons = {str(n): dict(weight=w, count=self.counts[str(n)],
                                 mean_atr=self.mean(str(n)) if self.counts[str(n)] else None)
                    for n, w in HORIZON_WEIGHTS.items()}
        value = sum(row['weight']*(row['mean_atr'] or 0.) for row in horizons.values())
        # 同一日的成交聚为一组，使用有效样本量降低少数日期对评分的影响。
        total = sum(self.dates.values())
        effective = total**2/sum(v*v for v in self.dates.values()) if total else 0.
        return dict(horizons=horizons, weighted_atr=value, days=len(self.dates),
                    effective_days=effective, confidence=effective/(effective+30))


def measure(candles: list, marks: list, spans: list | None, fee: float) -> dict:
    buy, sell, efficiency = Observations(), Observations(), Observations()
    for j, (rows, events) in enumerate(zip(candles, marks, strict=True)):
        indices = {row[0]: i for i, row in enumerate(rows)}
        intervals = spans[j] if spans is not None else [(0, len(rows))]
        bounds = []
        offset = 0
        for a, b in intervals:
            bounds.append((offset, offset+b-a))
            offset += b-a
        part = 0
        shares = cost = peak = 0.
        cash = 1.
        opening = last_exit = None
        fills = [p for p in events if p['kind'] == 'fill' and not p.get('forced')]
        for k, p in enumerate(fills):
            day, target = p['session'], p['target_weight']
            i = indices[day]
            price = p.get('price', rows[i][1])
            while i >= bounds[part][1]:
                part += 1
                last_exit = opening = None
            start, stop = bounds[part]
            # 按实际持股数量随价格漂移，计算加仓时真正增加的仓位比例。
            carried = shares*price/(cash+shares*price) if shares else 0.
            change = target-carried
            cash, shares = 1-target, target/price
            if not change:
                continue
            if change > 0:
                if not carried:
                    opening, peak = i, price
                cost = (cost*carried + price*change)/target
            if i-start < 5:
                continue
            hist = rows[max(start, i-50):i]
            first = max(start, i-14)
            atr = max(.001*rows[i-1][4], sum(
                max(rows[t][2], rows[t-1][4])-min(rows[t][3], rows[t-1][4])
                if t > start else rows[t][2]-rows[t][3] for t in range(first, i))/(i-first))
            path = rows[i:min(i+10, stop)]
            if change > 0:
                buy.observe(day, path, price, atr, fee, change, 1)
                if len(path) >= 5:
                    buy.add('mae', adverse_credit((price-min(r[3] for r in path[:5]))/atr), change)
                if len(hist) >= 10:
                    buy.add('position', position_credit(hist, price, atr), change)
                if len(path) == 10:
                    buy.add('hit', first_hit(path, price, atr), change)
                if not carried and last_exit and i-last_exit[0] <= 10 and len(path) >= 5:
                    saved = last_exit[1]-price-fee*(last_exit[1]+price)
                    efficiency.add('reentry', unit((saved+path[4][4]-price)/atr), change)
                end = min(indices[fills[k+1]['session']] if k+1 < len(fills) else stop, stop)
                peak = max(peak, max((r[2] for r in rows[i:end]), default=price))
            else:
                sell.observe(day, path, price, atr, fee, -change, -1)
                last_exit = (i, price)
                if opening is not None and peak-cost >= 2*atr:
                    sell.add('profit', max(0., min(1., (price-cost)/(peak-cost))), -change)
                nxt = indices[fills[k+1]['session']] if k+1 < len(fills) else stop
                if i+20 <= stop or nxt < stop:
                    high = max((r[2] for r in rows[i:min(i+20, nxt)]), default=price)
                    sell.add('miss', adverse_credit((high-price)/atr), -change)
                if price < cost and len(path) >= 5:
                    sell.add('stop', unit((price-path[4][4])/atr), -change)
                if opening is not None and target == 0:
                    churn = i-opening <= 5 and abs(price-cost) < atr
                    if churn and len(path) >= 5 and min(r[3] for r in path[:5]) <= price-atr:
                        churn = False
                    efficiency.add('clean', float(not churn), -change)
    b, s = buy.summary(), sell.summary()
    b.update(mae=buy.mean('mae'), position=buy.mean('position'), hit=buy.mean('hit'))
    s.update(profit=sell.mean('profit'), miss=sell.mean('miss'), stop=sell.mean('stop'))
    return dict(buy=b, sell=s, clean=efficiency.mean('clean'), reentry=efficiency.mean('reentry'))
