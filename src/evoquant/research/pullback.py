"""回踩与反弹实验。独立持仓状态，交易日收盘决策，下一开盘成交。"""
from dataclasses import dataclass
from math import isfinite

import numpy as np

from evoquant.research.features import _lag, _rolling
from evoquant.services.timing_experiment import TimingContext


@dataclass(frozen=True, slots=True)
class PullbackRules:
    policy: str = 'pullback'
    anchor: int = 10
    depth: float = 1.5
    trend: str = 'any'
    turn: str = 'any'
    drop: float = 0.
    rebound: float = 0.
    target: float = 2.
    stop: float = 4.
    trail: float = 0.
    hold: int = 10
    minimum: int = 1
    cooldown: int = 1
    breadth: float = .30
    stress: float = 28.
    ceiling: float = 1.
    weight: float = 1.
    cap: float = .08
    volume: float = 0.
    liquid: float = 1000000.
    exit_rule: str = 'mean'
    exit_level: float = 0.

    def __post_init__(self) -> None:
        if (self.policy != 'pullback' or self.anchor not in (3, 5, 10, 20, 50)
                or self.trend not in ('any','up','rising','weak','down','above','below')
                or self.turn not in ('any','green','firm','red','wick','recover','low','gap')
                or self.exit_rule not in ('mean','gain','fade','strong','weak','time')):
            raise ValueError('回踩规则无效')
        for value in (self.hold, self.minimum, self.cooldown, self.anchor):
            if type(value) is not int or not 0 <= value <= 252:
                raise ValueError('周期无效')
        for value in (self.depth, self.drop, self.rebound, self.target, self.stop, self.trail,
                      self.breadth, self.stress, self.ceiling, self.weight, self.cap, self.volume,
                      self.liquid, self.exit_level):
            if type(value) not in (int, float) or not isfinite(value):
                raise ValueError('参数必须是有限数值')
        if not (1 <= self.minimum <= self.hold and 0 < self.weight <= 1 and
                0 <= self.breadth <= self.ceiling <= 1 and 0 < self.cap <= 1 and
                min(self.depth,self.drop,self.rebound,self.trail,self.volume,self.liquid) >= 0
                and min(self.stop,self.target,self.stress) > 0):
            raise ValueError('回踩参数越界')


def add_signals(x: dict, group: dict) -> None:
    """注册表按连续片段重复调用，截断均线与价格变化。"""
    output = {}
    for j, symbol in enumerate(x['symbols']):
        live = np.flatnonzero(x['live'][:, j])
        c = x['close'][live, j]
        rows = [group[symbol][x['days'][i]] for i in live]
        h, low, vol = np.array([(r.high, r.low, r.volume) for r in rows], float).T
        means = {f'ma{n}': _rolling(c, n, np.mean) for n in (3, 5, 10, 20, 50)}
        prev = _lag(c, 1)
        fields = dict(**means, prev=prev, prior3=_lag(c, 3), low10=_rolling(low, 10, np.min),
                      rising=means['ma50'] > _lag(means['ma50'], 10),
                      firm=c >= low+.65*(h-low), wick=low < _rolling(low, 5, np.min),
                      ratio=vol/np.maximum(1., _rolling(vol, 20, np.mean)))
        for key, vals in fields.items():
            if key not in output:
                output[key] = np.zeros_like(x['close'], dtype=vals.dtype)
            output[key][live,j] = vals
    x['pullback'] = output


class PullbackStrategy:
    def __init__(self, x: dict, cfg: PullbackRules):
        self.x, self.cfg = x, cfg
        n = len(x['symbols'])
        self.basis, self.atr, self.peak = (np.zeros(n) for _ in range(3))
        self.age, self.cool = (np.zeros(n, int) for _ in range(2))
        self.held = np.zeros(n, bool)

    def plan(self, day: int, position: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        x, p = self.x, self.cfg
        live, c = x['live'][day], x['close'][day]
        a = x['signals']['atr'][day]
        f = {k:v[day] for k,v in x['pullback'].items()}
        held = position > 0
        opened = held & ~self.held
        self.cool[live] -= 1
        self.cool[self.held & ~held] = p.cooldown
        self.held = held
        self.basis[opened] = x['open'][day, opened]
        self.atr[opened] = x['signals']['atr'][max(day-1,0), opened]
        self.peak[opened] = self.basis[opened]
        self.age[opened] = 0
        active = live & held
        self.age[active] += 1
        self.peak[active] = np.maximum(self.peak[active], c[active])
        gain = c-self.basis
        take = gain >= p.target*self.atr
        rebound = c >= f[f'ma{p.anchor}']+p.exit_level*a
        exit_now = {'mean':take | rebound, 'gain':take, 'time':False,
                    'fade':(gain > 0) & (c < f['prev']), 'strong':rebound & f['firm'],
                    'weak':take | (rebound & (c < f['prev']))}[p.exit_rule]
        sig = np.zeros(len(c), np.int8)
        sig[active & (self.age >= p.minimum) & exit_now] = 2
        sig[active & (self.age >= p.hold)] = 3
        if p.trail:
            sig[active & (self.peak >= self.basis+p.target*self.atr)
                & (c <= self.peak-p.trail*self.atr)] = 4
        sig[active & (gain <= -p.stop*self.atr)] = 5
        market = x['market']
        if p.breadth <= market['breadth'][day] <= p.ceiling and market['vix'][day] < p.stress:
            up = f['ma20'] > f['ma50']
            trend = {'any':True, 'up':up, 'rising':f['rising'], 'weak':~up,
                     'down':~up & ~f['rising'], 'above':c>f['ma50'], 'below':c<f['ma50']}[p.trend]
            turn = {'any':True, 'green':c>f['prev'], 'firm':f['firm'], 'red':c<f['prev'],
                    'wick':f['wick'] & f['firm'], 'recover':c>x['open'][day],
                    'low':c<=f['low10'], 'gap':x['open'][day]<f['prev']-a}[p.turn]
            buy = (live & ~held & (self.cool <= 0) & trend & turn & np.isfinite(f['ma50'])
                   & (c <= f[f'ma{p.anchor}']-p.depth*a) & (a <= p.cap*c)
                   & (f['ratio'] >= p.volume)
                   & (x['turnover20'][day] >= max(p.liquid, market.get('min_turnover',0.))))
            if p.drop:
                buy &= (f['prior3']-c >= p.drop*a)
            if p.rebound:
                buy &= (c >= f['low10']+p.rebound*a)
            sig[buy] = 1
        return sig, (sig == 1)*p.weight

    def decide(self, context: TimingContext) -> dict[str, dict]:
        symbols = self.x['symbols']
        pos = np.fromiter((context.positions[s] for s in symbols), float)
        sig, weights = self.plan(self.x['index'][context.session], pos)
        labels = ('', '回踩入场', '反弹退出', '持有期到期', '移动保护', '入场风险止损')
        return {symbols[j]: dict(weight=float(weights[j]), reason=labels[sig[j]]) for j in np.flatnonzero(sig)}


def label(cfg: PullbackRules) -> str:
    from dataclasses import asdict
    defaults = asdict(PullbackRules())
    values = [f'{k}={v}' for k,v in asdict(cfg).items() if defaults[k] != v]
    return '回踩 · ' + ('、'.join(values) or '基础配置')
