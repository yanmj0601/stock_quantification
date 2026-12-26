"""组合训练诊断。按预定尺度独立计分，不改变原课题的资格、锁定或发布状态。"""
import math
from pathlib import Path

import numpy as np

from ..control import Journal
from ..evaluation_v2.batch import verified_report
from ..portfolio.metrics import measure
from ..runner import qualify


DIMENSIONS = ('收益能力', '风险控制能力', '选股能力', '市场仓位管理', '跨周期稳定性', '交易效率')
WEIGHTS = {
    'growth': (35, 15, 25, 10, 10, 5),
    'balanced': (25, 25, 20, 10, 15, 5),
    'defensive': (15, 35, 10, 15, 20, 5),
}


def _points(delta: float, scale: float) -> float:
    """与参照相同为 50 分，改善一个固定尺度加 25 分。"""
    if not math.isfinite(delta):
        raise ValueError('组合评价指标必须是有限数')
    return min(100., max(0., 50. + 25. * delta / scale))


def evaluate(report: dict, baseline: dict, *, max_drawdown: float = .30,
             min_improvement: float = .002) -> dict:
    """数值门槛与资料资格分开。固定池可得到诊断分，不能据此晋级。"""
    m, groups = report['metrics'], report['groups']
    spy, g, g0 = groups['SPY'], groups['G'], groups['G0']
    double = report['stress']['double']['annual']
    double_excess = double - spy['annual']
    limits = list(report['limitations'])
    matched = report.get('matched_annual')
    if matched is None:
        # 旧归档只有全池对照，和主动组的持仓数不同。H 含新仓过滤，不能算作选股贡献。
        comparison = groups['C']['annual']
        limits.append('旧归档以 G-C 代理选股差异，含集中度和仓位影响，不能等同同条件排序对照')
    else:
        comparison = matched
    edge = g['annual'] - comparison
    for field in ('annual', 'excess', 'winning_folds', 'exposure', 'turnover', 'unsettled'):
        if not math.isfinite(m[field]):
            raise ValueError(f'组合评价指标无效 {field}')
    if not report['folds'] or not 0 <= m['winning_folds'] <= len(report['folds']):
        raise ValueError('组合分段样本无效')
    if not math.isfinite(baseline['turnover']) or min(m['turnover'], baseline['turnover']) < 0:
        raise ValueError('组合换手或换手对照无效')
    # 对照若从未成交，保持零换手给中性分，新增换手按最差值处理。
    turnover_drop = (1. - m['turnover'] / baseline['turnover'] if baseline['turnover'] > 0.
                     else -float(m['turnover'] > 0.))
    components = {
        '收益能力': (_points(m['excess'], .05), _points(m['annual'] - baseline['annual'], .05)),
        '风险控制能力': (_points(spy['max_drawdown'] - m['max_drawdown'], .10),
                      _points(spy['underwater_days'] - m['underwater_days'], 252)),
        '选股能力': (_points(edge, .05),),
        '市场仓位管理': (_points(g['annual'] - g0['annual'], .10),
                       _points(g0['max_drawdown'] - g['max_drawdown'], .10)),
        '跨周期稳定性': (_points(m['worst_fold_excess'], .20),
                       100. * m['winning_folds'] / len(report['folds'])),
        '交易效率': (_points(turnover_drop, .50), _points(double_excess, .05)),
    }
    dimensions = {key: sum(parts) / len(parts) for key, parts in components.items()}
    scores = {style: sum(dimensions[k] * w for k, w in zip(DIMENSIONS, weights, strict=True)) / 100.
              for style, weights in WEIGHTS.items()}

    reasons = qualify('portfolio', m, baseline, True, limit=max_drawdown,
                      improvement=min_improvement)
    if double_excess <= 0:
        reasons.append('双倍交易成本下年化未超过 SPY')
    data_eligible = bool(report['eligible'] and report['sector_mode'] == 'historical'
                         and not m['unsettled'] and not report['risk']['unknown_days'])
    if not data_eligible and not report['limitations']:
        limits.append('历史行业、成分或结算证据不完整，限诊断')
    return dict(scores=scores, dimensions=dimensions, passed=not reasons, reasons=reasons,
                data_eligible=data_eligible, limitations=limits, spy_annual=spy['annual'],
                annual_double=double, double_excess=double_excess, matched_annual=matched,
                selection_edge=edge, selection_source='matched' if matched is not None else 'G-C',
                turnover_drop=turnover_drop)


def _verify_curve(report: dict) -> None:
    """只从封存的账户与 SPY 净值重算，不读行情，不重建或覆盖交易。"""
    cfg, curve = report['config'], report['curve']
    sessions = [day['session'] for day in curve]
    if not sessions or sessions != sorted(set(sessions)):
        raise ValueError('组合归档交易日顺序不一致')
    nav, spy = (np.array([cfg['initial_cash'], *(day[k] for day in curve)], dtype=float)
                for k in ('equity', 'spy'))
    if any(not np.isfinite(values).all() or np.any(values <= 0) for values in (nav, spy)):
        raise ValueError('组合归档存在非正或无效净值')
    summary, folds = measure(nav, spy, sessions, cfg['folds'])
    # 仅凭净值不能复原成交费用、换手和平均仓位，measure 对这三项只填入占位数。
    for key in ('cost', 'turnover', 'exposure'):
        del summary[key]
    if len(folds) != len(report['folds']):
        raise ValueError('组合归档分段数量不一致')
    benchmark, _ = measure(spy, spy, sessions, cfg['folds'])
    pairs = [(summary, report['metrics']), (benchmark, report['groups']['SPY']),
             *zip(folds, report['folds'], strict=True)]
    for actual, saved in pairs:
        for key, value in actual.items():
            if key in saved and saved[key] == value:
                continue
            if (isinstance(value, (float, int)) and isinstance(saved.get(key), (float, int))
                    and math.isclose(value, saved[key], rel_tol=1e-10, abs_tol=1e-12)):
                continue
            raise ValueError(f'组合曲线或分段指标不一致 {key}')


def reassess(root: Path) -> list[dict]:
    """限定两份原组合训练课题，核对快照、归档、净值与分段后返回独立重评摘要。"""
    log = Journal(root)
    rows = []
    identity = None
    for study, expected in (('leaders-study', 3), ('codex-selection', 1)):
        state = log.raw(study)
        if state['id'] != study or state['track'] != 'portfolio':
            raise ValueError('组合训练课题身份不一致')
        versions = [row['version'] for row in state['rounds']]
        if len(versions) != expected or len(set(versions)) != expected:
            raise ValueError(f'{study} 训练版本缺失、重复或数量不符')
        if identity is None:
            identity = state['snapshot']
        for n, row in enumerate(state['rounds'], 1):
            report = verified_report(log, state, row, identity)
            _verify_curve(report)
            evaluation = evaluate(report, report['baseline'], max_drawdown=state['max_drawdown'],
                                  min_improvement=state['min_improvement'])
            rows.append(dict(study=study, version=row['version'], round=n, snapshot=identity,
                             hypothesis=row['hypothesis'], group=report['group'],
                             metrics=report['metrics'], folds=report['folds'], evaluation=evaluation,
                             annual_double=evaluation['annual_double'],
                             matched_annual=evaluation['matched_annual']))
    return rows
