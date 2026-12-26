"""普通组合课题的对照、叠加与回放。"""
import pandas as pd

from ..control import Proposal
from ..data import Panel
from ..reference_positions import reference_targets
from .engine import run


def evaluate(panel: Panel, proposal: Proposal, value: pd.DataFrame, signals: pd.DataFrame | None,
             baseline: dict | None) -> tuple[dict, dict, None]:
    config = dict(rebalance=proposal.rebalance, max_positions=proposal.max_positions)
    overlay = reference_targets(panel, signals) if signals is not None else None
    report = run(panel, config, overlay, scores=value)
    if panel.members is not None:
        report['limitations'].append('历史成员与冻结训练股取交集，退市覆盖完整性仍需核验')
    if baseline is None:
        baseline = run(panel)['metrics']
    if proposal.overlay:
        report['without_timing'] = report['groups']['G']
    return report, baseline, None
