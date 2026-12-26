"""预先固定方向、尺度与硬门槛。增加候选不会改变其他版本的分数。"""
import math

# 一个尺度对应 25 分，负数表示越低越好。收益与回撤用小数，贡献用基点/股日。
RULES = {
    '买点识别': dict(weight=15, scales=dict(
        entry_edge_20=.01, entry_mae_5=-.02, missed_trends=-.05, entry_delay=-2.)),
    '趋势持有': dict(weight=25, scales=dict(
        trend_capture=.05, alternate_capture=.05, trend_exposure=.05)),
    '卖点识别': dict(weight=20, scales=dict(
        trend_net_20=-1., trend_lost_20=-1., net_20=-1.)),
    '动态仓位': dict(weight=15, scales=dict(
        sizing_20=1., turnover_relative=-.5, outside_down=-.10)),
    '风险控制': dict(weight=15, scales=dict(
        max_drawdown=-.05, median_dd=-.05, p90_dd=-.05, downside_avoidance=.05)),
    '泛化能力': dict(weight=10, scales=dict(
        annual=.02, median_return=.10, beat_hold=.10, paired_margin=.20, ex_five_excess=.10)),
}


def _number(value: object) -> bool:
    return isinstance(value, (float, int)) and math.isfinite(value)


def score(m: dict, base: dict) -> dict:
    parts, dimensions = {}, {}
    for label, group in RULES.items():
        values = []
        for k, scale in group['scales'].items():
            if _number(m.get(k)) and _number(base.get(k)):
                points = min(100., max(0., 50 + 25 * (m[k] - base[k]) / scale))
                parts[k] = points
                values.append(points)
            else:
                parts[k] = None
        dimensions[label] = sum(values)/len(values) if len(values) == len(group['scales']) else None
    total = None
    if None not in dimensions.values():
        total = sum(dimensions[k] * g['weight'] for k, g in RULES.items()) / 100
    return dict(total=total, dimensions=dimensions, components=parts)


def judge(m: dict, base: dict, *, research_only: bool = False,
          max_drawdown: float = 1., min_improvement: float = .002) -> dict:
    checks = {}
    reasons = []

    def check(key: str, title: str, op: str, target: float | None) -> None:
        actual = m.get(key)
        margin = None
        ok = False
        if _number(actual) and _number(target):
            margin = (target - actual) if op == '<=' else (actual - target)
            ok = bool(margin > 0 if op == ">" else margin >= 0)
        if not ok:
            reasons.append(title)
        checks[key] = dict(title=title, op=op, target=target, actual=actual, margin=margin, passed=ok)

    def limit(key: str, offset: float = 0., factor: float = 1.) -> float | None:
        return base[key] * factor + offset if _number(base.get(key)) else None

    check('annual', '扣费年化', '>=', limit('annual', max(.002, min_improvement)))
    drawdown = limit('max_drawdown')
    check('max_drawdown', '汇总回撤', '<=', min(drawdown, max_drawdown) if drawdown is not None else None)
    check('median_dd', '单股回撤中位数', '<=', limit('median_dd'))
    check('trend_capture', '趋势上涨参与', '>=', limit('trend_capture', -.01))
    check('trend_net_20', '趋势卖出净损失', '<=', limit('trend_net_20'))
    check('turnover', '换手', '<=', limit('turnover', factor=1.5))
    check('relative_wins', '分段胜出数', '>=', 2)
    check('stock_wins', '逐股胜出数', '>', limit('stocks', factor=.5))
    # 保留现行课题对主动成交和参与度的下限，避免空仓策略通过风险比较。
    check('exposure', '平均仓位', '>=', .2)
    check('active_days', '交易天数', '>=', 30)
    check('entries', '建仓样本', '>=', 30)
    check('exits', '清仓样本', '>=', 30)
    points = score(m, base)
    if points['total'] is None:
        reasons.append('评分样本不足')
    passed = not reasons
    if research_only:
        reasons.append('固定机制仅供诊断')
    return dict(passed=passed, qualified=not reasons, checks=checks, reasons=reasons, **points)
