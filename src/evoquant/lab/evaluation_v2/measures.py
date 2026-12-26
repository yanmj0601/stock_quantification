"""从逐股回放估算持仓参与和成交后果。后视窗口与信号输入严格分离。"""
import numpy as np

from .. import timing
from ..data import Panel
from ..timing import Replay


def _ratio(value: float, n: float) -> float | None:
    return float(value / n) if n else None


def _avg(x: np.ndarray) -> float | None:
    return float(x.mean()) if x.size else None


class Market:
    """与策略无关的统一分母。指标允许用段前历史，观察结果不越过分段末。"""

    def __init__(self, p: Panel):
        self.p = p
        self.days = {s: i for i, s in enumerate(p.close.index)}
        live = (p.volume > 0) & p.close.notna() & p.open.notna()
        price = p.close.where(live)
        ma = price.rolling(60).mean().shift()
        fast = price.rolling(20).mean().shift()
        valid = live.rolling(81).sum().eq(81)
        self.valid = valid.to_numpy()
        self.trend = (valid & (price.shift() > ma) & (ma > ma.shift(20))).to_numpy()
        self.alternate = (valid & (price.shift() > fast) & (fast > ma)).to_numpy()
        self.move = (price / p.open - 1).where(valid, 0).to_numpy()
        self.folds = timing.folds(p.close.index)
        self.good = {}
        for h in (5, 10, 20):
            starts = live.rolling(80+h).sum().eq(80+h).shift(1-h, fill_value=False)
            good = starts.to_numpy(copy=True)
            for start, end in self.folds:
                good[max(start, end-h+1):end] = False
            self.good[h] = good
        # 只计首尾都观测到的完整趋势，排除窗口、缺口、时间折边缘截断的片段。
        t = self.trend
        start, j = np.nonzero(t & ~np.roll(t, 1, axis=0))
        order = np.lexsort((start, j))
        start, j = start[order], j[order]
        end, k = np.nonzero(t & ~np.roll(t, -1, axis=0))
        end = end[np.lexsort((end, k))]
        block = np.zeros(len(t), dtype=int)
        for n, (a, b) in enumerate(self.folds):
            block[a:b] = n
        after = np.minimum(end + 1, len(t)-1)
        full = (self.valid[start-1, j] & self.valid[after, j] & (end+1 < len(t))
                & (block[start-1] == block[after]))
        self.episodes = start[full], end[full], j[full]
        prior = p.spy.shift(1) / p.spy.shift(61) - 1
        self.regimes = {k: mask.to_numpy() for k, mask in (
            ('up', prior > .05), ('sideways', prior.between(-.05, .05)), ('down', prior < -.05))}


def _exposure(mask: np.ndarray, move: np.ndarray, weight: np.ndarray) -> dict:
    change, w = move[mask], weight[mask]
    up, down = np.maximum(change, 0), np.maximum(-change, 0)
    return dict(days=len(w), exposure=_avg(w), capture=_ratio((up*w).sum(), up.sum()),
                down_capture=_ratio((down*w).sum(), down.sum()))


def _episodes(m: Market, weight: np.ndarray) -> dict:
    start, end, j = m.episodes
    n = len(weight)
    first = np.where(weight > 1e-10, np.arange(n, dtype=np.int32)[:, None], np.int32(n))
    first = np.minimum.accumulate(first[::-1], axis=0)[::-1][start, j]
    hit = first <= end
    return dict(count=len(start), missed=int((~hit).sum()), miss_rate=_avg(~hit),
                delay=_avg((first-start)[hit]), on_start=_avg(first == start))


def _observations(m: Market, r: Replay) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    rows = [(m.days[f['session']], j, f['action']) for j, fs in enumerate(r.fills) for f in fs]
    i, j, actions = zip(*rows) if rows else ([], [], [])
    return np.asarray(i, dtype=int), np.asarray(j, dtype=int), np.asarray(actions, dtype='U2')


def _select(i: np.ndarray, j: np.ndarray, valid: np.ndarray, h: int) -> np.ndarray:
    """逐股取首笔。窗口内后续操作计入实际路径，不再单独起算。"""
    keep = []
    prev, resume = -1, -1
    for k in np.flatnonzero(valid):
        if j[k] != prev or i[k] >= resume:
            keep.append(k)
            prev, resume = j[k], i[k]+h
    return np.asarray(keep, dtype=int)


def _delta(p: Panel, r: Replay, i: np.ndarray, j: np.ndarray, h: int) -> np.ndarray:
    """实际净值减去维持成交前现金与股数至期末的净值，以成交前开盘净值归一。"""
    before = r.equity[i-1, j]
    shares_value = before * r.exposure[i-1, j]
    cash = before - shares_value
    shares = shares_value / p.close.values[i-1, j]
    return ((r.equity[i+h-1, j] - cash - shares*p.close.values[i+h-1, j])
            / (cash + shares*p.open.values[i, j]))


def _buys(m: Market, r: Replay, i: np.ndarray, j: np.ndarray, h: int) -> dict:
    opening = m.p.open.values[i, j]
    move = m.p.close.values[i+h-1, j] / opening - 1
    low = m.p.low.values[i[:, None] + np.arange(h), j[:, None]].min(axis=1)
    edge = move - r.rate * (2 + move)
    return dict(count=len(i), edge=_avg(edge), hit=_avg(edge > 0),
                mae=_avg(np.maximum(0, 1-low/opening)), false_rate=_avg(low <= .97*opening))


def _sales(m: Market, r: Replay, i: np.ndarray, j: np.ndarray, actions: np.ndarray,
           h: int, increases: np.ndarray) -> dict:
    loss = -_delta(m.p, r, i, j, h)
    # 首次主动加回及恢复原仓位分开统计，价格漂移本身不视为回补。
    window = i[:, None] + np.arange(h)
    inc = increases[window, j[:, None]]
    pre = r.exposure[i-1, j] * m.p.open.values[i, j] / m.p.close.values[i-1, j]
    pre = pre / (1 - r.exposure[i-1, j] + pre)
    portion = r.exposure[window, j[:, None]] * m.p.open.values[window, j[:, None]]
    portion /= m.p.close.values[window, j[:, None]]
    portion /= 1 - r.exposure[window, j[:, None]] + portion
    restored = inc & (portion >= pre[:, None] - 1e-10)
    trend = m.trend[i, j]

    def group(mask: np.ndarray, days: int) -> dict:
        x = loss[mask]
        done = restored[mask].any(axis=1)
        return dict(days=days, count=len(x), reductions=int((actions[mask] == '减仓').sum()),
                    exits=int((actions[mask] == '清仓').sum()), missed=int((x > 0).sum()),
                    lost_bp=_ratio(np.maximum(x, 0).sum()*1e4, days),
                    saved_bp=_ratio(np.maximum(-x, 0).sum()*1e4, days),
                    net_bp=_ratio(x.sum()*1e4, days),
                    reentered=int(inc[mask].any(axis=1).sum()), restored=int(done.sum()),
                    restore_rate=_avg(done), restore_delay=_avg(restored[mask][done].argmax(axis=1)))
    return dict(all=group(np.ones(len(i), bool), int(m.good[h].sum())),
                trend=group(trend, int((m.good[h] & m.trend).sum())))


def _events(m: Market, r: Replay) -> tuple[dict, dict, dict]:
    i, j, a = _observations(m, r)
    sell = (a == '减仓') | (a == '清仓')
    increases = np.zeros_like(m.trend)
    increases[i[~sell], j[~sell]] = True
    buys, sales, actions = {}, {}, {}
    for h, good in m.good.items():
        valid = good[i, j]
        k = valid & (a == '建仓')
        buys[str(h)] = _buys(m, r, i[k], j[k], h)
        k = _select(i, j, valid & sell, h)
        sales[str(h)] = _sales(m, r, i[k], j[k], a[k], h, increases)
        # 只作敏感性检查。趋势前的卖出可能遮住紧随其后的趋势内卖出。
        inside = valid & sell & m.trend[i, j]
        k = _select(i, j, inside, h)
        days = sales[str(h)]['trend']['days']
        loss = -_delta(m.p, r, i[k], j[k], h)
        sales[str(h)]['trend_first'] = dict(raw=int(inside.sum()), count=len(k),
                                             net_bp=_ratio(loss.sum()*1e4, days))
        # 归因表从四类成交中一起去重，避免一段行情被按不同动作重复解释。
        k = _select(i, j, valid, h)
        delta = _delta(m.p, r, i[k], j[k], h)
        table = {}
        days = int(good.sum())
        for label, key in timing.ACTIONS.items():
            x = delta[a[k] == label]
            table[key] = dict(count=len(x), days=days, contribution_bp=_ratio(x.sum()*1e4, days),
                              positive=_avg(x > 0), mean=_avg(x))
        actions[str(h)] = table
    return buys, sales, actions


def _daily(equity: np.ndarray) -> np.ndarray:
    curve = np.r_[1., equity.mean(axis=1)]
    return curve[1:] / curve[:-1] - 1


def analyze(m: Market, r: Replay, reference: Replay) -> dict:
    """按完全相同的观测窗口比较两个逐股账户。所有统计量均用于训练后复盘。"""
    portion = r.exposure * m.p.open.values / m.p.close.values
    weight = np.where(m.valid, portion / (1-r.exposure+portion), 0.)
    trend = {k: _exposure(mask, m.move, weight) for k, mask in (
        ('main', m.trend), ('alternate', m.alternate), ('outside', m.valid & ~m.trend))}
    episodes = _episodes(m, weight)
    buys, sales, actions = _events(m, r)
    draw = (1-r.equity/np.maximum(1, np.maximum.accumulate(r.equity, axis=0))).max(axis=0)
    diff = r.equity[-1] - reference.equity[-1]
    wins, losses = int((diff > 0).sum()), int((diff < 0).sum())
    daily, base = _daily(r.equity), _daily(reference.equity)
    regimes = {k: dict(days=int(mask.sum()), mean_bp=_avg(daily[mask]*1e4),
                       excess_bp=_avg((daily-base)[mask]*1e4)) for k, mask in m.regimes.items()}
    size = [actions['20'][act]['contribution_bp'] for act in ('add', 'reduce')]
    metrics = dict(entry_edge_20=buys['20']['edge'], entry_mae_5=buys['5']['mae'],
                   missed_trends=episodes['miss_rate'], entry_delay=episodes['delay'],
                   trend_capture=trend['main']['capture'], alternate_capture=trend['alternate']['capture'],
                   trend_exposure=trend['main']['exposure'], outside_down=trend['outside']['down_capture'],
                   trend_net_20=sales['20']['trend']['net_bp'], trend_lost_20=sales['20']['trend']['lost_bp'],
                   net_20=sales['20']['all']['net_bp'], sizing_20=sum(size) if None not in size else None,
                   turnover_relative=_ratio(r.turnover, reference.turnover), stocks=len(diff),
                   stock_wins=wins, stock_losses=losses, paired_margin=(wins-losses)/len(diff),
                   median_dd=float(np.median(draw)), p90_dd=float(np.quantile(draw, .90)),
                   ex_five_excess=_avg(np.sort(diff)[:-5]))
    return dict(metrics=metrics, trend=trend, episodes=episodes, buys=buys, sales=sales,
                actions=actions, regimes=regimes)
