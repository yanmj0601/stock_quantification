"""确定性内核。候选只描述因果算子和受限参数，无文件、网络或发布入口。"""
from pathlib import Path

import numpy as np
import pandas as pd

from evoquant.research.inputs import digest, fingerprint
from . import timing
from .artifacts import archive
from .control import Journal, Proposal, event
from .data import load, reference, snapshot
from .exit_rules import controlled_exit
from .formula import calculate
from .portfolio import study as portfolio_study
from .protocol_versions import model_protocol
from .reference_positions import reference_targets as reference_targets

FEE = .0015


def protocol(state: dict | None = None) -> str:
    """只绑定本研究线使用的源码。评价门槛由 protocol_for 在执行协议之上单独绑定。"""
    base = Path(__file__).parent
    ticket = state or {}
    track, slot = ticket.get('track', 'timing'), ticket.get('slot') or 'model'
    # 各线共用 States 87 对照的分段、行情读取和可交易判断。特征与规则另由快照绑定。
    files = ['data.py', 'formula.py', 'control.py', 'runner.py',
             '../research/inputs.py', '../research/segments.py', '../research/registry.py',
             '../services/timing_experiment.py']
    if track == 'portfolio' and slot in ('model', 'rank'):
        scope = 'portfolio'
        files.extend(('reference_positions.py', 'universe.py', '../services/strength.py',
                      '../services/research_panel.py'))
        files.extend(str(path.relative_to(base)) for path in (base / 'portfolio').glob('*.py'))
    elif track == 'timing' and slot in ('model', 'exit'):
        scope = slot
        files.append('timing.py')
        if slot == 'exit':
            files.extend(('reference_positions.py', 'exit_rules.py'))
    else:
        raise ValueError('研究线与可改范围不符')
    current = fingerprint([scope, {name: digest(base / name) for name in files}])
    return model_protocol(current) if scope == 'model' else current


def qualify(track: str, metrics: dict, baseline: dict, eligible: bool,
            *, limit: float = .3, improvement: float = .002) -> list[str]:
    reasons = []
    if not eligible:
        reasons.append('缺少可核验的历史行业、成分或完整结算证据')
    if metrics['max_drawdown'] > limit:
        reasons.append('回撤超过上限')
    if metrics['exposure'] < .20:
        reasons.append('市场参与不足')
    if metrics['annual'] <= baseline['annual'] + improvement:
        reasons.append('年化净收益未超过对照及最小改善量')
    if track == 'portfolio':
        if metrics['excess'] <= 0 or metrics['winning_folds'] < 2:
            reasons.append('相对 SPY 超额或分段稳定性不足')
    else:
        if metrics['median_return'] < baseline['median_return'] or metrics['beat_hold'] < baseline['beat_hold']:
            reasons.append('逐股中位数或跑赢持有比例退化')
        if metrics['active_days'] < 30 or min(metrics['entries'], metrics['exits']) < 30:
            reasons.append('主动成交样本不足')
        if metrics.get('missed_rate', 1.) > baseline.get('missed_rate', 1.) or 'missed_rate' not in metrics:
            reasons.append('卖飞率未达标或观察窗口不足')
        if metrics.get('relative_wins', 0) < 2:
            reasons.append('至少两段需胜过 States 87')
    return reasons


class Engine:
    def __init__(self, root: Path, history: Path | None = None):
        self.identity = snapshot(root, history)
        self.panel = load(root, history)
        self.root = root
        self.history = history
        self._reference = None
        self.baselines = {}

    @property
    def signals(self) -> pd.DataFrame:
        if self._reference is None:
            self._reference = reference(self.panel, self.root)
        return self._reference

    def evaluate(self, s: dict, proposal: Proposal) -> tuple[dict, dict, timing.Replay | None]:
        panel = self.panel
        track = s['track']
        value = calculate(panel, proposal.formula)
        if s['track'] == 'portfolio':
            report, base, result = portfolio_study.evaluate(
                panel, proposal, value, self.signals if proposal.overlay else None, self.baselines.get(track))
            self.baselines[track] = base
            return report, base, result

        if track not in self.baselines:
            base = timing.simulate(panel, self.signals, FEE, sparse=True)
            self.baselines[track] = timing.diagnostics(panel, base)
        sparse = s['slot'] == 'exit'
        if sparse:
            value = controlled_exit(panel, self.signals, value, stop=s['hard_stop'])
        result = timing.simulate(panel, value, FEE, reason=proposal.hypothesis,
                                 stop=s['hard_stop'], sparse=sparse)
        report = timing.diagnostics(panel, result)
        report['baseline_folds'] = self.baselines[track]['folds']
        report['metrics']['relative_wins'] = sum(1 for a, b in zip(report['folds'], self.baselines[track]['folds'])
                                                 if a['net_return'] > b['net_return'])
        report['latest_targets'] = {k: float(v) if np.isfinite(v) else None
                                    for k, v in result.signals.iloc[-1].items()}
        report['stress'] = {}
        for label, rate in (('zero', 0.), ('double', FEE * 2)):
            stressed = timing.simulate(panel, value, rate, stop=s['hard_stop'], sparse=sparse)
            report['stress'][label] = float(stressed.equity[-1].mean() - 1)
        return report, self.baselines[track]['metrics'], result

    def execute(self, log: Journal, name: str, proposal: Proposal) -> str:
        s = log.raw(name)
        if s['snapshot'] != self.identity or s['protocol'] != protocol(s):
            raise RuntimeError('数据或协议已变化，请创建新课题')
        version = log.start(name, proposal)
        try:
            report, base, result = self.evaluate(s, proposal)
            if snapshot(self.root, self.history) != self.identity or s['protocol'] != protocol(s):
                raise RuntimeError('执行期间输入或协议发生改变')
            reasons = qualify(s['track'], report['metrics'], base, report.get('eligible', True),
                              limit=s['max_drawdown'], improvement=s['min_improvement'])
            report.update(snapshot=self.identity, version=version, engine=s['protocol'], baseline=base)
            folder = log.folder(name) / version
            artifact = archive(folder, report, self.panel, result)
            change = proposal.formula
            if s['track'] == 'portfolio':
                change += (f' · 每 {proposal.rebalance} 日，最多 {proposal.max_positions} 只，'
                           + ('叠加 States 87' if proposal.overlay else '独立选股'))
            log.finish(name, version, report['metrics'], base, reasons, change, artifact)
        except (ValueError, RuntimeError, OSError, ArithmeticError, TypeError) as exc:
            log.recover(name, f'本轮中止 · {type(exc).__name__}，详见本地执行日志')
            raise
        return version

    def register(self, log: Journal, ticket) -> None:
        log.create(ticket, self.identity)
        with log.edit(ticket.id) as state:
            state['training_end'] = self.panel.close.index[-1]
            state['protocol'] = protocol(state)
            event(state, 'market', 'summary', f'训练窗口 {self.panel.close.index[0]} 至 '
                  f'{state["training_end"]}，{self.panel.close.shape[1]} 只股票。VIX 滞后一日')
            if ticket.track == 'portfolio':
                event(state, 'selection', 'summary', '加载历史行业清单' if self.history else
                      '缺少历史行业与成分清单，限固定池诊断，禁止入选')
