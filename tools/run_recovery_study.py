"""在研究台登记四组固定对照，不参与候选选优和发布。"""
import argparse
import logging
from pathlib import Path

import numpy as np

from evoquant.lab import recovery, timing
from evoquant.lab.artifacts import archive
from evoquant.lab.control import Journal, Proposal, Ticket, event, lock
from evoquant.lab.data import DEFAULT_ROOT, snapshot
from evoquant.lab.formula import calculate
from evoquant.lab.recovery import Policy
from evoquant.lab.runner import Engine, FEE, protocol, qualify
from evoquant.research.inputs import digest, fingerprint

LOGGER = logging.getLogger(__name__)
PAIRS = (
    ('A · 复现原三档仓位', Policy(False, False)),
    ('B · 只在止损成交后等待满仓信号', Policy(True, False)),
    ('C · 只在持仓时放宽加减仓触发区间', Policy(False, True)),
    ('D · 同时等待回补确认并放宽加减仓区间', Policy(True, True)),
)


def _protocol() -> str:
    return fingerprint([protocol(), digest(Path(recovery.__file__)), digest(Path(__file__))])


def study(log: Journal, name: str, engine: Engine) -> None:
    """同一课题只消耗四次预算。中断轮按原约定记为已消耗，完整复验另建编号。"""
    ticket = Ticket(id=name, track='timing', title='止损回补与加减仓 · 四组机制对照',
                    objective='保持初次入场与18%硬止损不变，分离回补确认与持仓调节的影响。仅诊断',
                    budget=len(PAIRS), patience=len(PAIRS))
    panel = engine.panel
    identity = _protocol()
    with lock(log.folder(name) / 'runner.lock', block=False):
        if not (log.folder(name) / 'state.json').exists():
            log.create(ticket, engine.identity)
            with log.edit(name) as state:
                state['protocol'] = identity
                state['training_end'] = panel.close.index[-1]
                event(state, 'market', 'summary', f'{panel.close.index[0]} 至 {panel.close.index[-1]}，'
                      f'{panel.close.shape[1]} 只训练股，单边成本 {FEE:.2%}。只读冻结输入。')
        state = log.raw(name)
        if (state.get('protocol') != identity or state['snapshot'] != engine.identity
                or any(state[k] != v for k, v in ticket.model_dump().items())):
            raise RuntimeError('现有课题、代码或输入不同，需换用新编号')
        if state['inflight']:
            log.recover(name)
        if log.raw(name)['status'] != 'active':
            return

        base = timing.simulate(panel, engine.signals, FEE, sparse=True)
        baseline = timing.diagnostics(panel, base)
        reference = recovery.describe(base, panel)
        del base
        raw = calculate(panel, recovery.RAW)
        bands = calculate(panel, recovery.BANDS)
        for label, policy in PAIRS[state['used']:]:
            if log.raw(name)['status'] != 'active':
                break
            code = f'recovery(guard={policy.guard},band={policy.band})'
            version = log.start(name, Proposal(hypothesis=label, formula=code, summaries={
                'engineer': '固定规则对照，独立协议，仅供研究。成交当日按实际仓位判断，缺口撤单。',
            }))
            try:
                targets = recovery.intents(panel, raw, bands, policy, ticket.hard_stop)
                result = timing.simulate(panel, targets, FEE, stop=ticket.hard_stop, reason=label)
                report = timing.diagnostics(panel, result)
                details = recovery.describe(result, panel)
                metrics = report['metrics']
                metrics['relative_wins'] = sum(a['net_return'] > b['net_return']
                                               for a, b in zip(report['folds'], baseline['folds'], strict=True))
                metrics['relative_wins'] = int(metrics['relative_wins'])
                gate = qualify('timing', metrics, baseline['metrics'], True,
                               limit=ticket.max_drawdown, improvement=ticket.min_improvement)
                last = {k: float(v) if np.isfinite(v) else None for k, v in result.signals.iloc[-1].items()}
                stress = {}
                for key, fee in [('zero', 0.), ('double', 2 * FEE)]:
                    stressed = timing.simulate(panel, targets, fee, stop=ticket.hard_stop)
                    stress[key] = float(stressed.equity[-1].mean() - 1)
                    del stressed
                report.update(snapshot=engine.identity, version=version, engine=identity, research_only=True,
                              policy=vars(policy), raw=recovery.RAW, bands=recovery.BANDS,
                              recovery=details, baseline_recovery=reference, baseline=baseline['metrics'],
                              gate_reasons=gate, baseline_folds=baseline['folds'], latest_targets=last, stress=stress)
                if snapshot(engine.root) != engine.identity or _protocol() != identity:
                    raise RuntimeError('执行期间输入或代码发生改变')
                artifact = archive(log.folder(name) / version, report, panel, result)
                del result
                summary = (f"{label}。清仓 {metrics['exits']} 次，下一交易日回补 "
                           f"{details['immediate_reentries']} 次，加减仓共 "
                           f"{metrics['additions'] + metrics['reductions']} 次，最大回撤 {metrics['max_drawdown']:.2%}")
                log.finish(name, version, metrics, baseline['metrics'],
                           ['固定机制对照，仅供诊断'] + gate, summary, artifact)
                LOGGER.info('%s %s 年化 %.2f%%', version, summary, metrics['annual'] * 100)
            except (ValueError, RuntimeError, OSError, ArithmeticError, TypeError) as exc:
                log.recover(name, f'本轮中止 · {type(exc).__name__}，详见本地执行日志')
                raise


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=DEFAULT_ROOT)
    parser.add_argument('--id', default='recovery-pairs')
    args = parser.parse_args()
    study(Journal(), args.id, Engine(args.root))
