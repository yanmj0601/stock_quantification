"""五档技术判断的离线预研。信号和后验反馈分开，均不更改订单。"""
import numpy as np

from evoquant.research.robot import Rules, Strategy, paused
from evoquant.services.timing_diagnostics import HORIZON_WEIGHTS

LABELS = {2: '强烈买入', 1: '买入', 0: '持有', -1: '卖出', -2: '强烈卖出'}


def classify(f: dict, action: np.ndarray, blocked: bool) -> np.ndarray:
    """按技术形态每日判断。已有订单优先，退出覆盖同日的看涨形态。"""
    level = np.zeros(len(action), dtype=np.int8)
    level[f['broken'] | f['bear']] = -1
    level[f['broken'] & f['bear'] & f['reversal']] = -2
    if not blocked:
        setup = (f['pulse'] | f['entry'] | f['spring']) & ~f['bear']
        level[setup | np.isin(action, [1, 10, 13, 16, 21])] = 1
        level[setup & f['entry'] & f['pulse'] & ~f['probe']] = 2
    level[np.isin(action, [5, 19, 23])] = -1
    level[np.isin(action, [3, 4, 24])] = -2
    return level


def episode_starts(level: np.ndarray, live: np.ndarray) -> np.ndarray:
    """每段连续同档只计一次，缺线或换档后重新观察。"""
    first = live.copy()
    first[1:] &= ~live[:-1] | (level[1:] != level[:-1])
    return first


def daily_calls(x: dict, fills: dict, cfg: Rules) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """按日消费当日及过往实际成交。末日强制结算不参与仓位判断。"""
    labels = np.zeros(x['live'].shape, dtype=np.int8)
    actions = np.zeros_like(labels)
    weights = np.zeros_like(x['close'])
    targets = np.full_like(weights, np.nan)
    dates = {day.isoformat(): i for i, day in enumerate(x['days'])}
    for j, symbol in enumerate(x['symbols']):
        for point in fills[symbol]['points']:
            if point['kind'] == 'fill' and not point['forced']:
                targets[dates[point['session']], j] = point['target_weight']
    robot = Strategy(x, cfg)
    # 未调仓则持股数不变。用上次成交后的仓位和价格推算当日收盘仓位。
    base = np.zeros(weights.shape[1])
    price = np.ones_like(base)
    position = base.copy()
    for i, live in enumerate(x['live']):
        traded = np.isfinite(targets[i])
        base[traded] = targets[i, traded]
        price[traded] = x['open'][i, traded]
        stock = base[live] * x['close'][i, live] / price[live]
        position[live] = stock / (1 - base[live] + stock)
        weights[i] = position
        actions[i], _ = robot.plan(i, position)
        f = {key: values[i] for key, values in x['signals'].items()}
        labels[i] = classify(f, actions[i], paused(x['market'], i, cfg))
    return labels, weights, actions


def feedback(level: np.ndarray, opening: np.ndarray, close: np.ndarray, atr: np.ndarray,
             position: np.ndarray, fee: float) -> dict[int, np.ndarray]:
    """逐股以次日开盘至第 n 日收盘做事后诊断，缺口不跨越，未成熟留空。"""
    valid = np.isfinite(opening) & np.isfinite(close)
    missing = np.r_[0, np.cumsum(~valid)]
    result = {}
    for n in HORIZON_WEIGHTS:
        values = result[n] = np.full(len(close), np.nan)
        if n >= len(close):
            continue
        start = np.flatnonzero((missing[n+1:] == missing[:-n-1]) &
                               np.isfinite(atr[:-n]) & (atr[:-n] > 0))
        p, end = opening[start+1], close[start+n]
        cost = fee*(p+end)
        sign = np.sign(level[start])
        # 持有包括空仓等待。与事后最佳增减仓比较，只记本可避免的损失。
        stock = position[start] * p / close[start]
        held = stock / (1-position[start]+stock)
        regret = ((1-held)*np.maximum(end-p-cost, 0.) + held*np.maximum(p-end-cost, 0.))
        values[start] = np.where(sign == 0, -regret, sign*(end-p)-cost) / atr[start]
    return result


def weighted_success(values: dict[int, np.ndarray]) -> np.ndarray:
    """同一信号各期扣费后方向正确记 1，否则记 0。未成熟时不推算剩余期限。"""
    return sum(w * np.where(np.isfinite(values[n]), values[n] > 0, np.nan)
               for n, w in HORIZON_WEIGHTS.items())


def conviction_points(level: np.ndarray, hit: np.ndarray) -> np.ndarray:
    """相对中性预测的平方误差改善乘 10，按各期正确与否加权。持有单列反馈。"""
    p = np.where(np.abs(level) == 2, .8, .6)
    error = hit * (1-p)**2 + (1-hit) * p**2
    return np.where(level == 0, np.nan, 10 * (.25-error))


def prior_hit_rate(daily: np.ndarray) -> np.ndarray:
    """仅用截至昨天已完成全部反馈的近 252 个交易日，至少 60 个不同信号日。"""
    stop = np.maximum(0, np.arange(len(daily))-max(HORIZON_WEIGHTS))
    start = np.maximum(0, stop-252)
    count = np.r_[0, np.cumsum(np.isfinite(daily))]
    sums = np.r_[0., np.nancumsum(daily)]
    n = count[stop] - count[start]
    return np.divide(sums[stop]-sums[start], n, out=np.full(len(daily), np.nan), where=n >= 60)


def calibrate(labels: np.ndarray, live: np.ndarray, outcomes: np.ndarray) -> tuple[np.ndarray, dict]:
    """同日不同股票等权。强档历史不足或未超过普通档的期望得分时退回普通档。"""
    levels = labels.copy()
    starts = episode_starts(labels, live)
    rates = {}
    for side in (2, -2):
        eligible = starts & (labels == side) & np.isfinite(outcomes)
        count = eligible.sum(axis=1)
        daily = np.divide(np.where(eligible, outcomes, 0.).sum(axis=1), count,
                          out=np.full(len(labels), np.nan), where=count > 0)
        rates[side] = prior_hit_rate(daily)
        downgrade = (labels == side) & ~(rates[side][:, None] > .70 + 1e-12)
        levels[downgrade] = side // 2
    return levels, rates


def hindsight(level: np.ndarray, close: np.ndarray, opening: np.ndarray, position: np.ndarray,
              atr: np.ndarray, values: dict[int, np.ndarray]) -> dict[str, np.ndarray]:
    """对每天的判断逐期复盘。涨跌幅从次日开盘算，结论不回传给日信号。"""
    n = len(close)
    end = max(HORIZON_WEIGHTS)
    fields = {}
    rate = np.zeros(n)
    live = np.isfinite(opening) & np.isfinite(close)
    gaps = np.r_[0, np.cumsum(~live)]
    i = np.arange(n)
    for h, weight in HORIZON_WEIGHTS.items():
        ok = np.where(level == 0, values[h] >= -.5, values[h] > 0)
        fields[f'{h}日判定'] = np.where(np.isfinite(values[h]), np.where(ok, '对', '错'), '')
        rate += weight*ok
        move = np.full(n, np.nan)
        used = np.flatnonzero((i+h < n) & (gaps[np.minimum(i+h+1, n)] == gaps[i]))
        move[used] = close[used+h]/opening[used+1]-1
        fields[f'{h}日涨跌幅'] = move
    ready = np.logical_and.reduce([np.isfinite(values[h]) for h in HORIZON_WEIGHTS])
    rate[~ready] = np.nan
    verdict = np.full(n, '待验证', dtype='<U6')
    verdict[~np.isfinite(atr) | (atr <= 0)] = '预热不足'
    verdict[gaps[np.minimum(i+end+1, n)] > gaps[i]] = '缺线'
    verdict[ready] = '分歧'
    verdict[rate > .5+1e-12] = '正确'
    wrong = rate < .5-1e-12
    verdict[wrong] = '错误'
    reason = np.full(n, '', dtype='<U10')
    reason[wrong & (level > 0)] = '买入未获利'
    reason[wrong & (level < 0)] = '卖后未跌够'
    reason[wrong & (level < 0) & (fields['5日涨跌幅'] >= .03-1e-12)] = '卖飞'
    reason[wrong & (level == 0) & (position == 0)] = '空仓踏空'
    reason[wrong & (level == 0) & (position == 1)] = '持仓未减'
    reason[wrong & (level == 0) & (position > 0) & (position < 1)] = '部分仓位未调整'
    early = ready & (values[1] <= 0) & (values[3] <= 0) & (values[5] > 0) & (values[10] > 0)
    reason[early & (level > 0)] = '买早后上涨'
    reason[early & (level < 0)] = '卖早后下跌'
    fields.update(加权正确比例=rate, 复盘结论=verdict, 诊断=reason)
    return fields
