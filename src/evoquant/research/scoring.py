"""V5 仅在回放后评价买卖时机，决策过程不可读取评分样本。"""
from math import ceil, fsum

from evoquant.research.point_quality import unit

import numpy as np

from evoquant.services.timing_benchmarks import curve_metrics


def passive_paths(x: dict, fee: float) -> np.ndarray:
    """每股首个可交易日开盘买入，固定股数，末日可成交才扣退出费用。"""
    live = x['live']
    first = live.argmax(axis=0)
    cols = np.arange(live.shape[1])
    basis = x['open'][first, cols] * (1 + fee)
    paths = np.ones((len(live)+1, len(cols)))
    for i, active in enumerate(live):
        paths[i+1] = paths[i]
        paths[i+1, active] = x['close'][i, active] / basis[active]
    paths[-1, live[-1]] *= 1 - fee
    return paths


def benchmark_curves(days: list, prices: dict) -> dict:
    stamps = [d.isoformat() for d in days]
    result = {}
    for name in ('SPY', 'QQQ'):
        values = prices.get(name, {})
        prior = max((d for d in values if d < stamps[0]), default=None)
        if prior and all(d in values for d in stamps):
            curve = np.array([values[d] for d in [prior, *stamps]], dtype=float)
            if np.all(np.isfinite(curve) & (curve > 0)):
                result[name] = curve / curve[0]
    return result


def controls(x: dict, fee: float) -> dict:
    return dict(fee=fee, hold=passive_paths(x, fee), days=x['days'],
                etfs=benchmark_curves(x['days'], x['market'].get('etf_closes', {})))


def years(curve: np.ndarray, days: list, spy: np.ndarray | None) -> list[dict]:
    result = []
    start = 0
    for i, d in enumerate(days, 1):
        if i == len(days) or days[i].year != d.year:
            result.append(dict(year=d.year, sessions=i-start, net_return=float(curve[i]/curve[start]-1),
                               spy=float(spy[i]/spy[start]-1) if spy is not None else None))
            start = i
    return result


def score(curve: np.ndarray, net: np.ndarray, move: np.ndarray, quality: list, drawdown: float,
          worst: float, comparisons: dict | None, points: dict) -> dict:
    """七项总计 100 分。样本约束独立于分值，不能靠一次集中卖出获取资格。"""
    n = len(net)
    sessions = len(curve)-1
    covered = sum(q['exits'] > 0 for q in quality)/n
    exposure = np.array([q['exposure'] for q in quality])
    power = 252/max(252, sessions)
    relative = (1 + net)**power - (1 + move)**power
    buy, sell = points['buy'], points['sell']
    required = max(1, sessions//126)
    eligible = covered >= .1 and min(buy['days'], sell['days']) >= required
    info = dict(buy_days=buy['days'], sell_days=sell['days'], required_days=required,
                buy=buy['confidence'], sell=sell['confidence'])
    b = 8*unit(buy['weighted_atr'], .5)+5*buy['mae']+4*buy['position']+3*buy['hit']
    s = 8*unit(sell['weighted_atr'], .5)+5*sell['profit']+4*sell['miss']+3*sell['stop']
    # 未出现某个方向的价格变动时，该股方向判断取中性。
    direction = float(np.mean([q['capture']+q['avoidance']-1
                               if q['capture'] is not None and q['avoidance'] is not None else 0.
                               for q in quality]))
    trim = int(.05*n)
    central = np.sort(relative)[trim:n-trim]
    # 与持有比较时净损益相同的股票计半胜。
    def win_rate(delta: np.ndarray) -> float:
        return float(np.mean(delta > 1e-12)+.5*np.mean(abs(delta) <= 1e-12))

    breadth = 4*win_rate(net-move)+3*unit(float(np.median(relative)), .10)+3*unit(float(central.mean()), .10)
    tail = float(np.sort(relative)[:ceil(.1*n)].mean())
    timing, improvement = 10., 2.
    result = dict(eligible=eligible, active_exit_coverage=covered, point_quality=points,
                  confidence=info, direction_edge=direction)
    if comparisons:
        hold = comparisons['hold']
        matched = 1 + (hold-1) @ exposure / n
        passive = hold.mean(axis=1)
        control = curve_metrics(matched.tolist())
        result.update(passive=curve_metrics(passive.tolist()), matched=control,
                      timing_excess=float(curve[-1]-matched[-1]),
                      annual_returns=years(curve, comparisons['days'], comparisons['etfs'].get('SPY')))
        paired = (1+net)**power - (1+(hold[-1]-1)*exposure)**power
        timing = (10*unit(float(curve[-1]**power-matched[-1]**power), .10)
                  +6*unit(float(np.median(paired)), .10)+4*win_rate(paired))
        improvement = 4*unit(control['max_drawdown']-drawdown, .10)
    fee = (comparisons or {}).get('fee', 0.)
    drag = float(np.mean([q['turnover'] for q in quality]))*power*(fee+.0015)
    efficiency = 2*points['clean'] + 2*unit(.015-drag, .015) + points['reentry']
    strength = min(info['buy'], info['sell'])
    components = dict(buy=10+(b-10)*info['buy'], sell=10+(s-10)*info['sell'],
                      timing=timing, direction=15*unit(direction, .10), breadth=breadth,
                      risk=improvement+3*unit(worst, .20)+3*unit(tail, .20),
                      efficiency=2.5+(efficiency-2.5)*strength)
    result.update(score_components=components, score=fsum(components.values()) if eligible else -2.)
    return result
