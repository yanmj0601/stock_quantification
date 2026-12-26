"""同一训练窗口的 20 个调仓起点配对诊断。各起点高度重叠，不用于正式准入。"""
import math
from numbers import Real
from statistics import fmean, median


COUNT = 20
TAIL = 4
LIMIT = .30
DIMENSIONS = ('收益能力', '尾部收益', '回撤风险', '跨起点稳定性', '交易效率')
WEIGHTS = {
    'balanced': (25, 15, 25, 20, 15),
    'growth': (35, 20, 15, 15, 15),
    'defensive': (15, 15, 35, 20, 15),
}


def _points(delta: float, scale: float) -> float:
    """差额为零计 50 分，改善一个预定尺度加 25 分，不随候选变化。"""
    return min(100., max(0., 50. + 25. * delta / scale))


def _number(row: dict, key: str) -> float:
    value = row.get(key)
    if isinstance(value, bool) or not isinstance(value, Real) or not math.isfinite(value):
        raise ValueError(f'组合起点指标缺失或无效 {key}')
    return float(value)


def _series(rows: list[dict]) -> dict[str, list[float]]:
    if len(rows) != COUNT:
        raise ValueError('组合评价必须覆盖全部 20 个调仓起点')
    fields = ('annual', 'excess', 'max_drawdown', 'exposure', 'winning_folds',
              'turnover', 'underwater_days')
    series = {key: [] for key in (*fields, 'double', 'spy')}
    for offset, row in enumerate(rows):
        if not isinstance(row, dict) or not isinstance(row.get('metrics'), dict):
            raise ValueError('组合起点记录或指标缺失')
        if type(row.get('offset')) is not int or row['offset'] != offset:
            raise ValueError('调仓起点须按 0 至 19 一一对应')
        m = {key: _number(row['metrics'], key) for key in fields}
        if (not 0 <= m['max_drawdown'] <= 1 or not 0 <= m['exposure'] <= 1 + 1e-10
                or m['winning_folds'] not in (0, 1, 2, 3)
                or m['underwater_days'] < 0 or m['turnover'] < 0):
            raise ValueError(f'起点 {offset} 的组合指标超出范围')
        for key, value in m.items():
            series[key].append(value)
        series['double'].append(_number(row, 'annual_double'))
        series['spy'].append(m['annual'] - m['excess'])
    return series


def _summarize(x: dict, a5: dict, a6: dict) -> dict:
    for ref in (a5, a6):
        if not all(math.isclose(a, b, rel_tol=1e-10, abs_tol=1e-12)
                   for a, b in zip(x['spy'], ref['spy'], strict=True)):
            raise ValueError('组合与 A5、A6 同起点的 SPY 基准不一致')
    annual, drawdown = x['annual'], x['max_drawdown']
    # SPY 从年化减超额反推，不能把相减产生的机器舍入误差当作双倍费用胜出。
    double_excess = [v - b for v, b in zip(x['double'], x['spy'], strict=True)]
    summary = dict(
        mean_annual=fmean(annual), median_annual=median(annual), worst_annual=min(annual),
        tail_annual=fmean(sorted(annual)[:TAIL]), mean_spy=fmean(x['spy']),
        mean_excess=fmean(x['excess']), beats_spy=sum(v > 0 for v in x['excess']),
        mean_drawdown=fmean(drawdown), worst_drawdown=max(drawdown),
        tail_drawdown=fmean(sorted(drawdown)[-TAIL:]), within_limit=sum(v <= LIMIT for v in drawdown),
        mean_underwater=fmean(x['underwater_days']), worst_underwater=max(x['underwater_days']),
        mean_double=fmean(x['double']), worst_double=min(x['double']),
        mean_double_excess=fmean(double_excess), double_wins=sum(v > 1e-12 for v in double_excess),
        fold_wins=sum(v >= 2 for v in x['winning_folds']), mean_turnover=fmean(x['turnover']),
        mean_exposure=fmean(x['exposure']), min_exposure=min(x['exposure']),
    )
    for name, ref in (('a5', a5), ('a6', a6)):
        summary['beat_' + name] = sum(v > b for v, b in zip(annual, ref['annual'], strict=True))
        summary['mean_delta_' + name] = summary['mean_annual'] - fmean(ref['annual'])
    return summary


def _dimensions(x: dict, a6: dict, s: dict) -> dict:
    # 低收益与高回撤各自按其最差四个起点取均值，二者不一定发生在同一组起点。
    losses = sorted(x['excess'])[:TAIL]
    turnover = fmean(a6['turnover'])
    saved = (1. - s['mean_turnover'] / turnover if turnover > 0
             else -float(s['mean_turnover'] > 0))
    return {
        '收益能力': fmean((_points(s['mean_excess'], .05), _points(median(x['excess']), .05))),
        '尾部收益': fmean((_points(fmean(losses), .10), _points(losses[0], .10))),
        '回撤风险': fmean((_points(LIMIT - s['mean_drawdown'], .10),
                         _points(LIMIT - s['tail_drawdown'], .10),
                         _points(LIMIT - s['worst_drawdown'], .10),
                         _points(fmean(a6['underwater_days']) - s['mean_underwater'], 252))),
        '跨起点稳定性': fmean(s[k] for k in (
            'within_limit', 'beats_spy', 'fold_wins', 'beat_a5', 'beat_a6')) * 100 / COUNT,
        '交易效率': fmean((_points(s['mean_double_excess'], .05), s['double_wins'] * 100 / COUNT,
                         _points(saved, .50))),
    }


def evaluate(phases: list[dict], a5: list[dict], a6: list[dict]) -> dict:
    """比较同一起点下的年化净收益。数值准入、相对 A6 改善和 A5 挑战单独记录。"""
    x, ref5, ref6 = map(_series, (phases, a5, a6))
    s = _summarize(x, ref5, ref6)
    dimensions = _dimensions(x, ref6, s)
    scores = {style: math.fsum(dimensions[k] * w for k, w in zip(DIMENSIONS, weights, strict=True)) / 100
              for style, weights in WEIGHTS.items()}
    checks = (
        (s['within_limit'] >= 16, '最大回撤不超过 30% 的起点不足 16 个'),
        (s['beats_spy'] >= 16, '年化跑赢 SPY 的起点不足 16 个'),
        (s['double_wins'] >= 14, '双倍成本年化跑赢 SPY 的起点不足 14 个'),
        (s['mean_annual'] > s['mean_spy'], '平均年化未超过 SPY'),
        (s['fold_wins'] >= 16, '至少两段跑赢 SPY 的起点不足 16 个'),
        (s['min_exposure'] >= .20, '存在平均仓位低于 20% 的起点'),
    )
    reasons = [reason for passed, reason in checks if not passed]
    improved = (not reasons and s['mean_delta_a6'] > 0
                and s['within_limit'] >= sum(v <= LIMIT for v in ref6['max_drawdown'])
                and s['worst_drawdown'] <= max(ref6['max_drawdown']))
    reaches_a5 = s['mean_delta_a5'] >= 0
    return dict(scores=scores, dimensions=dimensions, summary=s, passed=not reasons,
                reasons=reasons, improved=improved, reaches_a5=reaches_a5,
                challenge=improved and reaches_a5, data_eligible=False,
                limitations=['固定训练池的 20 个起点共享行情，仅用于敏感性诊断，禁止晋级'])
