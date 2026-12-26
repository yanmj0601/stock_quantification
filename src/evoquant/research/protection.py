"""训练股市场宽度控制参与时段，个股独立保护本金和浮盈。"""
from dataclasses import dataclass
from math import isfinite

import numpy as np

from evoquant.research.features import _lag, _rolling
from evoquant.research.segments import spans_for
from evoquant.services.timing_experiment import TimingContext


@dataclass(frozen=True, slots=True)
class Guard:
    enter: str = 'm100'
    leave: str = 'm100'
    low: float = .5
    high: float = .7
    panic: float = 40.
    resume: float = 40.
    stop: float = 0.
    arm: float = 0.
    trail: float = 0.
    cooldown: int = 0
    confirm: int = 1
    liquid: float = 0.
    cap: float = 1.
    bounce: float = 0.
    rollover: float = 0.
    retreat: float = 0.
    floor: float = 0.
    weight: float = 1.

    def __post_init__(self) -> None:
        for key in (self.enter, self.leave):
            if (not isinstance(key, str) or len(key) < 2 or key[0] not in 'md'
                    or not key[1:].isdigit() or not 1 <= int(key[1:]) <= 252):
                raise ValueError('宽度周期无效')
        if any(type(v) not in (int, float) or not isfinite(v) or v < 0 for v in
               (self.low, self.high, self.panic, self.resume, self.stop, self.arm, self.trail,
                self.liquid, self.cap, self.bounce, self.rollover, self.retreat, self.floor, self.weight)):
            raise ValueError('保护参数必须为非负有限数值')
        if not (0 < self.low < self.high <= 1 and 0 < self.resume <= self.panic
                and 0 < self.weight <= 1 and 0 < self.cap <= 1 and self.retreat < 1
                and self.floor < self.low and max(self.bounce, self.rollover) < 1
                and type(self.cooldown) is int and 0 <= self.cooldown <= 252
                and type(self.confirm) is int and 1 <= self.confirm <= 60):
            raise ValueError('保护参数越界')


def breadth(days: list, train: dict, keys: set[str]) -> dict[str, np.ndarray]:
    """只含训练股，m 为此前均线，d 为此前收盘价。缺口后重新预热。"""
    hits = {k: np.zeros(len(days)) for k in keys}
    counts = {k: np.zeros(len(days)) for k in keys}
    for bars in train.values():
        for start, stop in spans_for(days, bars):
            c = np.array([bars[d].close for d in days[start:stop]], float)
            for key in keys:
                n = int(key[1:])
                if len(c) <= n:
                    continue
                ref = _lag(c, n) if key[0] == 'd' else _rolling(c, n, np.mean)
                hits[key][start:stop] += c > ref
                counts[key][start:stop] += np.isfinite(ref)
    return {k: np.divide(hits[k], counts[k], out=np.full(len(days), np.nan), where=counts[k] > 0)
            for k in keys}


class Protection:
    def __init__(self, x: dict, cfg: Guard):
        self.x, self.cfg = x, cfg
        n = len(x['symbols'])
        self.cost, self.atr, self.peak = (np.zeros(n) for _ in range(3))
        self.cool, self.streak = (np.zeros(n, int) for _ in range(2))
        self.held = np.zeros(n, bool)
        self.enabled = False
        self.trough, self.crest = 1., 0.
        self.armed = False

    def plan(self, day: int, position: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        x, p = self.x, self.cfg
        m = x['market']
        entry, exit_value = (m['guard'][key][day] for key in (p.enter, p.leave))
        vix = m['vix'][day]
        panic = vix >= p.panic or entry < p.floor
        if panic:
            self.enabled, self.armed = False, False
            self.trough, self.crest = 1., 0.
        elif self.enabled:
            self.crest = max(self.crest, exit_value)
            if self.crest >= p.high and self.crest - exit_value >= p.rollover:
                self.enabled, self.armed = False, False
                self.trough, self.crest = 1., 0.
        elif vix < p.resume and exit_value < p.high:
            if entry < p.low:
                self.armed = True
                self.trough = min(self.trough, entry)
            if self.armed and entry - self.trough >= p.bounce:
                self.enabled, self.crest = True, exit_value

        live = x['live'][day]
        c = x['close'][day]
        a = x['signals']['atr'][day]
        held = position > 0
        new = held & ~self.held
        self.cool[live] -= 1
        self.cool[self.held & ~held] = p.cooldown
        self.held = held
        self.cost[new] = x['open'][day, new]
        self.atr[new] = x['signals']['atr'][max(day-1, 0), new]
        self.peak[new] = self.cost[new]
        active = live & held
        self.peak[active] = np.maximum(self.peak[active], c[active])
        signals = np.zeros(len(c), np.int8)
        if self.enabled and vix < p.resume:
            allowed = live & ~held & (self.cool <= 0) & (a <= p.cap*c)
            allowed &= x['turnover20'][day] >= max(p.liquid, m.get('min_turnover', 0.))
            signals[allowed] = 1
        if not self.enabled:
            signals[active] = 3 if panic else 2
        if p.stop:
            signals[active & (c <= self.cost-p.stop*self.atr)] = 4
        if p.trail or p.retreat:
            hit = active & (self.peak >= self.cost+p.arm*self.atr)
            if p.trail:
                hit &= c <= self.peak-p.trail*self.atr
            if p.retreat:
                hit &= c <= self.peak*(1-p.retreat)
            self.streak[~hit] = 0
            self.streak[hit] += 1
            signals[(self.streak >= p.confirm) & (signals == 0)] = 5
        return signals, (signals == 1)*p.weight

    def decide(self, context: TimingContext) -> dict[str, dict]:
        syms = self.x['symbols']
        pos = np.fromiter((context.positions[s] for s in syms), float)
        sig, weights = self.plan(self.x['index'][context.session], pos)
        reasons = ('', '宽度回落入场', '市场过热退出', '市场风险退出', '成本保护', '浮盈保护')
        return {syms[j]: dict(weight=float(weights[j]), reason=reasons[sig[j]]) for j in np.flatnonzero(sig)}


def assess(row: dict, up: float | None, down: float | None) -> dict:
    """保留 V5 原分，资格额外要求组合正收益并跑赢等仓位持有。"""
    eligible = row['eligible'] and up is not None and down is not None
    c = row['score_components']
    factor = min(1., up/.4, down/.4) if eligible else 0.
    adjusted = row['score'] - (1-factor)*(c['timing']+c['direction']) if eligible else -2.
    profitable = row['mean_strategy_return'] > 0 and row['timing_excess'] > 0
    return dict(up=up, down=down, adjusted=adjusted, profitable=profitable,
                passed=bool(eligible and profitable and adjusted >= 60))


def opportunities(x: dict) -> dict:
    """仅用于回放后评估，按股等权，扣除预热和跨缺口窗口。"""
    close = x['close']
    result = {}
    for n, threshold in ((5, 2), (10, 3)):
        result[n] = []
        valid = np.zeros_like(close, dtype=bool)
        for j, spans in enumerate(x['spans']):
            for a, b in spans:
                if b-a >= 15+n:
                    valid[a+14:b-n, j] = True
        move = close[n:] - close[:-n]
        for direction in (1, -1):
            i, j = np.nonzero(valid[:-n] & (direction*move > 0)
                              & (direction*move >= threshold*x['signals']['atr'][1:len(close)-n+1]))
            freq = np.bincount(j)
            weights = 1 / freq[j] / np.count_nonzero(freq) if len(i) else np.array([])
            result[n].append((i+1, j, move[i, j]/close[i, j], weights))
    return result


def participation(events: dict, equity: np.ndarray) -> tuple[float | None, float | None]:
    values = [[], []]
    for n, pair in events.items():
        for side, (i, j, change, weights) in enumerate(pair):
            if len(i):
                gain = np.clip((equity[i+n, j]/equity[i, j]-1)/change, 0., 1.)
                values[side].append(float((weights*(gain if side == 0 else 1-gain)).sum()))
    return tuple(sum(v)/2 if len(v) == 2 else None for v in values)


def fill_accuracy(x: dict, orders: list, fee: float) -> dict:
    """比较实际主动成交后的方向，不把订单日开盘前的跳空计入收益。"""
    from evoquant.services.timing_diagnostics import HORIZON_WEIGHTS

    days = {d.isoformat(): i for i, d in enumerate(x['days'])}
    stop = np.zeros(x['close'].shape, dtype=int)
    for j, spans in enumerate(x['spans']):
        for a, b in spans:
            stop[a:b, j] = b
    events = {'buy': [], 'sell': []}
    for j, series in enumerate(orders):
        previous = 0.
        for p in series:
            if p['forced']:
                continue
            i, price = days[p['session']], p['price']
            side = p.get('side') or ('buy' if p['target_weight'] > previous else 'sell')
            previous = p['target_weight']
            if i+max(HORIZON_WEIGHTS) <= stop[i, j]:
                events[side].append((i, j, price))
    result = {}
    for side, trades in events.items():
        if not trades:
            result[side] = dict(count=0, hit=None)
            continue
        i, j, price = np.array(trades).T
        wins = {}
        for n in HORIZON_WEIGHTS:
            end = x['close'][i.astype(int)+n-1, j.astype(int)]
            delta = (end-price) if side == 'buy' else (price-end)
            wins[n] = float(np.mean(delta > fee*(price+end)))
        result[side] = dict(count=len(trades), days=len(np.unique(i)),
                            horizons={str(n): v for n, v in wins.items()},
                            hit=sum(w*wins[n] for n, w in HORIZON_WEIGHTS.items()))
    return result
