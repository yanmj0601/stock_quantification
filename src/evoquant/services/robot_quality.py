"""用成交时间评价多头买卖点。事后标签不可用于信号或强度计算。"""
from statistics import fmean


def robot_state(points: list[dict], day: str) -> str:
    weight = 0
    for point in points:
        if point['session'] > day or point.get('forced'):
            continue
        target = point.get('target_weight')
        if point['kind'] == 'trigger' and point['session'] == day:
            if target is None:
                return '开多' if point['side'] == 'buy' else '开空'
            if target == 0:
                return '退出' if weight > 0 else '回补空头'
            if target > 0:
                return '开多' if weight <= 0 else ('加仓' if target > weight else '减仓')
            return '开空' if weight >= 0 else '调整空头'
        if point['kind'] == 'fill' and target is not None:
            weight = target
    return '持有' if weight > 0 else '空头' if weight < 0 else '等待'


def diagnose(candles: list, points: list[dict], *, breaks: set[str] | None = None) -> dict:
    """按固定股数让仓位随价格变动，成交时才重置权重。缺口仅切断事件窗口。"""
    boundaries = [i for i, row in enumerate(candles) if breaks and row[0] in breaks]
    boundaries.append(len(candles))
    start = part = 0
    fills = {p['session']: p for p in points if p['kind'] == 'fill' and not p.get('forced')}
    entries, exits, reentries, missed, false_entries, recaptured = [], [], [], [], [], []
    pullbacks, lags = [], []
    up = down = captured = avoided = exposure = turnover = 0.
    weight = peak = 0.
    last_exit = None
    gross = 1.
    previous = candles[0][1] if candles else None
    for i, (day, opening, high, _, close) in enumerate(candles):
        if i == boundaries[part]:
            part += 1
            start, last_exit = i, None
        fill = fills.get(day)
        overnight = opening / previous - 1
        carried = weight * (1 + overnight) / (1 + weight * overnight)
        target = max(0., fill['target_weight']) if fill else carried
        # 隔夜跳空归旧仓，当日开盘后归新仓。
        for move, fraction in ((overnight, weight), (close / opening - 1, target)):
            gross *= 1 + fraction * move
            if move > 0:
                up += move
                captured += fraction * move
            else:
                down -= move
                avoided -= (1 - fraction) * move
        previous = close
        turnover += abs(target - carried)
        if target and not weight:
            entries.append(i)
            peak = opening
            if i - start >= 10:
                lags.append(opening / min(c[3] for c in candles[i-10:i]) - 1)
            if i + 4 < boundaries[part]:
                false_entries.append(min(c[3] for c in candles[i:i+5]) <= opening * .97)
            if last_exit is not None and i - last_exit <= 10:
                reentries.append(i)
                if i + 4 < boundaries[part]:
                    recaptured.append(candles[i+4][4] > opening)
        if weight and not target:
            last_exit = i
            exits.append(i)
            pullbacks.append(max(0, 1 - opening / peak))
            if i + 4 < boundaries[part]:
                missed.append(candles[i+4][4] >= opening * 1.03)
        if target:
            peak = max(peak, high)
        weight = target * close / (opening + target * (close - opening))
        exposure += weight
    excess = gross - candles[-1][4] / candles[0][1] if candles else None
    return dict(gross_excess=excess, entries=len(entries), exits=len(exits), reentries=len(reentries),
                missed=fmean(missed) if missed else None, exit_samples=len(missed),
                false_entries=fmean(false_entries) if false_entries else None, entry_samples=len(false_entries),
                recaptured=fmean(recaptured) if recaptured else None, reentry_samples=len(recaptured),
                giveback=fmean(pullbacks) if pullbacks else None, lag=fmean(lags) if lags else None,
                capture=captured / up if up else None, avoidance=avoided / down if down else None,
                exposure=exposure / len(candles) if candles else None, turnover=turnover)
