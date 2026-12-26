"""四状态独立决策。复用行情特征和成交接口，不继承基线的交易状态。"""
from dataclasses import dataclass
from math import isfinite

import numpy as np

from evoquant.research.features import _lag, _rolling
from evoquant.research.robot import paused
from evoquant.services.timing_experiment import TimingContext

UP, DOWN, TURN, RANGE = 1, 2, 3, 4
ADD, TRAIL, STOP, BEAR_EXIT, FAILED, TIMEOUT, TOP, FLOOR, CENTER, LOWER = range(5, 15)
LABELS = {
    UP: '上行 · 突破、动量或回踩收回', DOWN: '下行 · RSI 超卖收回下降通道下沿',
    TURN: '反转 · 放量收涨或动量启动', RANGE: '震荡 · 箱底跌破收回',
    ADD: '上行 · 确认加仓', TRAIL: '上行 · 最高收盘回撤保护',
    STOP: '入场风险止损', BEAR_EXIT: '下行 · 连续确认退出',
    FAILED: '反转 · 跌回 MA10 下方', TIMEOUT: '试仓到期',
    TOP: '震荡 · 箱顶回落', FLOOR: '震荡 · 箱底失守',
    CENTER: '下行 · 回到回归中线', LOWER: '下行 · 再次失守通道下沿',
}


@dataclass(frozen=True, slots=True)
class RegimeRules:
    policy: str = 'four_states'
    trail: float = 8.
    confirm: int = 3
    initial: float = .3
    box_size: float = .5
    breadth: float = .3
    stress: float = 28.
    oversold: bool = False

    def __post_init__(self) -> None:
        if self.policy != 'four_states' or type(self.oversold) is not bool:
            raise ValueError('四状态模型名称或反弹开关无效')
        if type(self.confirm) is not int or not 1 <= self.confirm <= 250:
            raise ValueError('下行确认日数无效')
        for key in ('trail', 'initial', 'box_size', 'breadth', 'stress'):
            value = getattr(self, key)
            if type(value) not in (int, float) or not isfinite(value) or value <= 0:
                raise ValueError(f'{key} 必须为有限正数')
            object.__setattr__(self, key, float(value))
        if max(self.initial, self.box_size) >= 1 or self.breadth > 1:
            raise ValueError('试仓比例须小于 1，市场宽度不能超过 1')


def prior_rsi(close: np.ndarray) -> np.ndarray:
    """Wilder 14 日 RSI，输出对齐到下一根信号日。"""
    values = np.full(len(close), np.nan)
    if len(close) <= 15:
        return values
    moves = np.diff(close)
    gain = np.maximum(moves[:14], 0).mean()
    loss = np.maximum(-moves[:14], 0).mean()
    for i in range(15, len(close)):
        values[i] = 100 * gain / (gain + loss) if gain + loss else 50.
        move = moves[i - 1]
        gain = (13 * gain + max(move, 0)) / 14
        loss = (13 * loss + max(-move, 0)) / 14
    return values


def channel_signals(close: np.ndarray, low: np.ndarray, atr: np.ndarray) -> dict:
    """只用前 20 根拟合，下沿不随信号日的新低移动。"""
    center, lower, slope = (np.full(len(close), np.nan) for _ in range(3))
    if len(close) > 20:
        past = np.lib.stride_tricks.sliding_window_view(close, 21)[:, :-1]
        t = np.arange(20) - 9.5
        slope[20:] = past @ t / (t @ t)
        mean = past.mean(axis=1)
        center[20:] = mean + 10.5 * slope[20:]
        residuals = past - mean[:, None] - slope[20:, None] * t
        lower[20:] = center[20:] - np.maximum(1.5 * residuals.std(axis=1), atr[20:])
    snapback = ((slope < 0) & (prior_rsi(close) <= 25) & (low <= lower)
                & (close > lower) & (close < center) & (close > _lag(close, 1)))
    return dict(snapback=snapback, center_hit=close >= center, lower_fail=close < lower,
                slope=slope)


def classify(up: np.ndarray, down: np.ndarray, turn: np.ndarray, box: np.ndarray) -> np.ndarray:
    """趋势连续两根至少三票才确认，已有趋势可由两票维持。零表示暂不判断。"""
    states = np.zeros(len(up), np.int8)
    for i in range(len(states)):
        previous = states[i-1] if i else 0
        if up[i] >= 3 and i and up[i-1] >= 3:
            states[i] = UP
        elif turn[i]:
            states[i] = TURN
        elif down[i] >= 3 and i and down[i-1] >= 3:
            states[i] = DOWN
        elif (previous == UP and up[i] >= 2) or (previous == DOWN and down[i] >= 2):
            states[i] = previous
        elif box[i]:
            states[i] = RANGE
    return states


def details(cfg: RegimeRules) -> dict:
    bear = '下行 RSI≤25 后收回下降通道下沿试仓 15%' if cfg.oversold else '下行禁买'
    return dict(
        entry=f'四状态独立决策。上行突破、动量或回踩收回，反转放量或动量，震荡箱底收回。{bear}。未确认不开仓。',
        exit=f'上行初始 8 ATR、盈利 3 ATR 后回撤 {cfg.trail:g} ATR。反转失守 MA10 或满 10 根退出，'
             f'箱体看箱顶回落与箱底失守，两者保护 2 ATR。连续下行 {cfg.confirm} 根退出普通仓。'
             + ('下行反弹仓看中线、失守下沿、1.5 ATR 或满 5 根。' if cfg.oversold else ''),
        position=f'上行 100%，反转 {cfg.initial:.0%}，震荡 {cfg.box_size:.0%}。反转或箱体转强可加满。'
                 f'宽度低于 {cfg.breadth:.0%} 或前日 VIX 达 {cfg.stress:g} 暂停买入和加仓。次日开盘成交。')



def add_regimes(x: dict, group: dict) -> None:
    """补充四状态特征，按个股有行情的日期取样，不向前填充。"""
    f = x['signals']
    for j, symbol in enumerate(x['symbols']):
        live = x['live'][:, j]
        rows = [group[symbol][x['days'][i]] for i in np.flatnonzero(live)]
        c = x['close'][live, j]
        low = np.array([b.low for b in rows])
        volume = np.array([b.volume for b in rows])
        atr = f['atr'][live, j]
        m10, m20, m50 = (_rolling(c, n, np.mean) for n in (10, 20, 50))
        rising = m20 > _lag(m20, 5)
        pulse = f['pulse'][live, j]
        extra = channel_signals(c, low, atr)
        drift = 20 * extra.pop('slope')
        tilt = m20 - _lag(m20, 5)
        up = np.sum([c > m20, m20 > m50, tilt > .3*atr, drift > 1.5*atr], axis=0)
        down = np.sum([c < m20, m20 < m50, tilt < -.3*atr, drift < -1.5*atr], axis=0)
        recent = _rolling(down >= 3, 15, np.sum) >= 3
        turn = (recent & (c > m10) & (c > _lag(c, 3))
                & ((_lag(c, 1) > _lag(m10, 1)) | (c > _rolling(c, 5, np.max))))
        high = np.array([b.high for b in rows])
        width = _rolling(high, 20, np.max) - _rolling(low, 20, np.min)
        box = ((abs(tilt) < .8*atr) & (width >= 2*atr) & (width <= 7*atr)
               & (abs(drift) <= 1.5*atr))
        state = classify(up, down, turn, box)
        state[:20] = 0
        # 单日对照只用于事后诊断，不参与订单。
        quick = np.select([up >= 3, turn, down >= 3, box], [UP, TURN, DOWN, RANGE], 0)
        quick[:20] = 0
        extra['quick'] = quick.astype(np.int8)
        valid = (volume > 0) & (atr <= .08 * c)
        retest = valid & rising & (low <= m20) & f['add'][live, j]
        bounce = valid & (pulse | ((volume >= 1.2 * _rolling(volume, 20, np.mean)) & (c > _lag(c, 1))))
        extra['snapback'] &= valid
        extra.update(state=state, retest=retest, bounce=bounce, below10=c < m10)
        for name, arr in extra.items():
            if name not in f:
                f[name] = np.zeros(x['live'].shape, dtype=arr.dtype)
            f[name][live, j] = arr


class RegimeStrategy:
    def __init__(self, x: dict, cfg: RegimeRules):
        self.x, self.cfg = x, cfg
        n = len(x['symbols'])
        self.origin, self.age, self.streak, self.pending = (np.zeros(n, int) for _ in range(4))
        self.basis, self.risk, self.peak = (np.zeros(n) for _ in range(3))
        self.last_day = -1

    def plan(self, day: int, position: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        live, price = self.x['live'][day], self.x['close'][day]
        f = {k: values[day] for k, values in self.x['signals'].items()}
        state, cfg = f['state'], self.cfg
        held = live & (position > 0)
        flat = live & (position == 0)
        self.origin[flat] = 0
        if self.last_day != day - 1:
            self.pending.fill(0)
            self.streak.fill(0)
        self.last_day = day
        opened = held & (self.origin == 0)
        self.origin[opened] = self.pending[opened]
        self.origin[held & (self.pending == ADD)] = UP
        self.basis[opened] = self.x['open'][day, opened]
        self.risk[opened] = self.x['signals']['atr'][max(day - 1, 0), opened]
        self.peak[opened] = self.basis[opened]
        self.peak[held] = np.maximum(self.peak[held], price[held])
        self.age[opened] = 0
        self.age[held] += 1
        self.streak[~live | (state != DOWN)] = 0
        self.streak[live & (state == DOWN)] += 1

        action = np.zeros(len(position), np.int8)
        weights = np.zeros(len(position))
        trend = held & (self.origin == UP)
        bounce = held & (self.origin == DOWN)
        trial = held & (self.origin == TURN)
        box = held & (self.origin == RANGE)
        action[trend & (self.peak >= self.basis + 3*self.risk)
               & (price <= self.peak - cfg.trail*f['atr'])] = TRAIL
        action[trial & (self.age >= 10)] = TIMEOUT
        action[trial & f['below10']] = FAILED
        action[box & f['box_exit']] = TOP
        action[box & f['box_fail']] = FLOOR
        action[held & ~bounce & (self.streak >= cfg.confirm)] = BEAR_EXIT
        action[bounce & (self.age >= 5)] = TIMEOUT
        action[bounce & f['center_hit']] = CENTER
        action[bounce & f['lower_fail']] = LOWER
        stop = np.where(trend, 8., np.where(bounce, 1.5, 2.))
        action[held & (price <= self.basis - stop*self.risk)] = STOP

        if not paused(self.x['market'], day, cfg):
            action[flat & (state == UP) & (f['entry'] | f['pulse'] | f['retest'])] = UP
            action[flat & (state == TURN) & f['bounce']] = TURN
            action[flat & (state == RANGE) & f['spring']] = RANGE
            if cfg.oversold:
                action[flat & (state == DOWN) & f['snapback']] = DOWN
            action[(trial | box) & (state == UP) & f['add'] & (action == 0)] = ADD
            weights[(action == UP) | (action == ADD)] = 1.
            weights[action == TURN] = cfg.initial
            weights[action == RANGE] = cfg.box_size
            weights[action == DOWN] = .15
        self.pending = action.copy()
        return action, weights

    def decide(self, context: TimingContext) -> dict:
        symbols = self.x['symbols']
        position = np.fromiter((context.positions[s] for s in symbols), float)
        action, weight = self.plan(self.x['index'][context.session], position)
        return {symbols[j]: dict(weight=float(weight[j]), reason=LABELS[action[j]])
                for j in np.flatnonzero(action)}
