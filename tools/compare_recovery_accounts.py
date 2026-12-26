"""按同一训练股比较四组账户，并把持仓规则中的两个变化进一步拆开。"""
import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from evoquant.lab.artifacts import read_round
from evoquant.lab.control import Journal, event
from evoquant.lab.data import DEFAULT_ROOT, Panel, snapshot
from evoquant.lab.formula import calculate
from evoquant.lab.recovery import BANDS, RAW, Policy, intents
from evoquant.lab.runner import Engine, FEE
from evoquant.lab.timing import diagnostics, simulate


def _drawdowns(series: np.ndarray) -> np.ndarray:
    high = np.maximum(1., np.maximum.accumulate(series, axis=0))
    return (1 - series / high).max(axis=0)


def paired(candidate: np.ndarray, base: np.ndarray) -> dict:
    """先做同股相减，再汇总。同一列在两边剔除，避免用两个不同股票池作比较。"""
    if candidate.shape != base.shape or candidate.ndim != 2 or not candidate.size:
        raise ValueError('逐股账户矩阵必须非空且同形')
    gain = candidate[-1] - base[-1]
    draw, reference = _drawdowns(candidate), _drawdowns(base)
    lower = draw < reference
    return dict(wins=int((gain > 0).sum()), losses=int((gain < 0).sum()), ties=int((gain == 0).sum()),
                median_drawdown=float(np.median(draw)), base_median_drawdown=float(np.median(reference)),
                lower_drawdown=int(lower.sum()), both=int(((gain > 0) & lower).sum()),
                median_gain=float(np.median(gain)), mean_gain=float(gain.mean()),
                mean_gain_ex_top5=float(np.sort(gain)[:-5].mean()) if len(gain) > 5 else None)


def split_adjustments(panel: Panel, raw: pd.DataFrame, bands: pd.DataFrame,
                      stop: float) -> dict[str, pd.DataFrame]:
    """两个额外对照都沿用 A 的初次建仓与止损后回补。"""
    hold = intents(panel, raw, raw, Policy(False, True), stop)
    wider = intents(panel, raw, bands, Policy(False, True), stop)
    # 只复原持仓中性区的八成目标。缺口、预热、原入场和止损指令均保留。
    neutral = wider.isna() & bands.eq(.8) & raw.notna() & (panel.volume > 0) & panel.close.notna()
    return dict(neutral_hold=hold, wider_only=wider.mask(neutral, .8))


def compare(log: Journal, name: str, root: Path) -> dict:
    state = log.raw(name)
    if state['track'] != 'timing' or state['snapshot'] != snapshot(root) or len(state['rounds']) != 4:
        raise ValueError('需要同一冻结窗口的四组完整实验')
    engine = Engine(root)
    panel = engine.panel
    raw = calculate(panel, RAW)
    bands = calculate(panel, BANDS)
    stop = state['hard_stop']
    base = simulate(panel, engine.signals, FEE, sparse=True)
    reference = diagnostics(panel, base)['metrics']
    # 与 timing.diagnostics 的同股持有基准保持一致，首个可用开盘建仓，末日按市值计。
    close = panel.close.ffill().values
    first = panel.open.bfill().iloc[0].values
    hold = np.where(np.isfinite(close), close / first / (1 + FEE), 1.)
    equity = {'reference': base.equity, 'hold': hold}
    del base
    supplemental = {}
    for key, row in zip('ABCD', state['rounds'], strict=True):
        report = read_round(log, name, row['version'])
        policy = Policy(key in 'BD', key in 'CD')
        if (not report.get('research_only') or report.get('policy') != vars(policy)
                or report['snapshot'] != engine.identity or report['baseline'] != reference
                or report['engine'] != state['protocol'] or report['version'] != row['version']
                or report['raw'] != RAW or report['bands'] != BANDS):
            raise ValueError('对照规则或基线不匹配')
        result = simulate(panel, intents(panel, raw, bands, policy, stop), FEE, stop=stop)
        metrics = diagnostics(panel, result)['metrics']
        if any(report['metrics'][k] != v for k, v in metrics.items()):
            raise ValueError(f'{key} 组指标与冻结报告不一致')
        equity[key] = result.equity
        del result
    for key, targets in split_adjustments(panel, raw, bands, stop).items():
        result = simulate(panel, targets, FEE, stop=stop)
        supplemental[key] = diagnostics(panel, result)['metrics']
        equity[key] = result.equity
        del result

    complete = panel.close.notna().all().to_numpy()
    groups = dict(all=np.ones_like(complete), full=complete, partial=~complete)
    pairs = [(c, b) for c in 'ABCD' for b in ('reference', 'hold')]
    pairs += [('C', 'A'), ('B', 'A'), ('D', 'B'), ('D', 'C'), ('D', 'A'),
              ('neutral_hold', 'A'), ('wider_only', 'A')]
    if snapshot(root) != engine.identity:
        raise RuntimeError('执行期间行情发生变化')
    return dict(study=name, snapshot=engine.identity, supplemental=supplemental,
                versions=[row['version'] for row in state['rounds']],
                hold_annual=float(hold[-1].mean() ** (252 / len(hold)) - 1),
                hold_max_drawdown=float(_drawdowns(hold.mean(axis=1))),
                comparisons={f'{a}-{b}': {
                    key: paired(equity[a][:, mask], equity[b][:, mask])
                    for key, mask in groups.items() if mask.any()} for a, b in pairs})


def record(log: Journal, report: dict) -> None:
    """只为已结束的诊断课题追加去重摘要，不变更结论或策略版本。"""
    data = report['comparisons']
    c, d = data['C-reference']['all'], data['D-C']['all']
    total = sum(c[k] for k in ('wins', 'ties', 'losses'))
    summary = (f"逐股复核共 {total} 只。C 组相对 States 87 有 {c['wins']} 只收益更高，"
               f"{c['both']} 只同时降低最大回撤。C 组逐股最大回撤中位数 {c['median_drawdown']:.2%}，"
               f"仅 {data['C-hold']['all']['wins']} 只跑赢同股持有。再加回补确认后，"
               f"D 相对 C 有 {d['wins']} 胜、{d['losses']} 负、{d['ties']} 平。仅限训练复盘。")
    with log.edit(report['study']) as state:
        if (state['status'] != 'no_candidate' or state['snapshot'] != report['snapshot']
                or [r['version'] for r in state['rounds']] != report['versions']):
            raise RuntimeError('课题状态或版本发生变化')
        if not any(e['summary'] == summary for e in state['events']):
            event(state, 'analyst', 'summary', summary)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=DEFAULT_ROOT)
    parser.add_argument('--study', default='recovery-pairs')
    parser.add_argument('--record', action='store_true', help='在研究中心追加逐股复核摘要')
    args = parser.parse_args()
    journal = Journal()
    result = compare(journal, args.study, args.root)
    if args.record:
        record(journal, result)
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
