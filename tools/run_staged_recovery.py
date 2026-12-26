"""固定 C 组的普通持仓规则，只在硬止损真正成交后对照四条恢复路径。"""
import argparse
import logging
from pathlib import Path

import numpy as np

from evoquant.lab import recovery, staged, timing
from evoquant.lab.artifacts import archive
from evoquant.lab.control import Journal, Proposal, Ticket, event, lock
from evoquant.lab.data import DEFAULT_ROOT, snapshot
from evoquant.lab.runner import Engine, FEE, protocol, qualify
from evoquant.research.inputs import digest, fingerprint

LOGGER = logging.getLogger(__name__)
PLANS = (
    ('E · 立即试仓 25%，再半仓、满仓', staged.Plan(.25, False)),
    ('F · 站上 5 日线后试仓 25%，再半仓、满仓', staged.Plan(.25, True)),
    ('G · 立即恢复半仓，再满仓', staged.Plan(.5, False)),
    ('H · 站上 5 日线后恢复半仓，再满仓', staged.Plan(.5, True)),
)


def _identity() -> str:
    return fingerprint([protocol(), digest(Path(recovery.__file__)), digest(Path(staged.__file__)),
                        digest(Path(__file__))])


def _control(panel, result: timing.Replay) -> dict:
    report = timing.diagnostics(panel, result)
    return dict(metrics=report['metrics'], folds=report['folds'],
                sensitivity=staged.sensitivity(result, panel), episodes=staged.episodes(result, panel))


def _evaluate(engine: Engine, inputs: staged.Signals, ticket: Ticket, controls: dict,
              control: timing.Replay, label: str, plan: staged.Plan) -> tuple[dict, timing.Replay]:
    panel = engine.panel
    targets = staged.orders(panel, inputs, plan, ticket.hard_stop)
    result = timing.simulate(panel, targets, FEE, stop=ticket.hard_stop, reason=label)
    report = timing.diagnostics(panel, result)
    base = controls['States 87']
    metrics = report['metrics']
    metrics['relative_wins'] = sum(int(a['net_return'] > b['net_return'])
                                   for a, b in zip(report['folds'], base['folds'], strict=True))
    gate = qualify('timing', metrics, base['metrics'], True, limit=ticket.max_drawdown,
                   improvement=ticket.min_improvement)
    episodes = staged.episodes(result, panel)
    if sum(episodes[k] for k in ('full', 'restopped', 'open_partial', 'unrecovered')) != metrics['exits']:
        raise RuntimeError('回补状态与清仓次数未对齐')
    stress = {}
    for key, rate in (('zero', 0.), ('double', 2 * FEE)):
        replay = timing.simulate(panel, targets, rate, stop=ticket.hard_stop)
        stress[key] = float(replay.equity[-1].mean() - 1)
        del replay
    report.update(research_only=True, plan=vars(plan), controls=controls, baseline=base['metrics'],
                  baseline_folds=base['folds'], episodes=episodes, gate_reasons=gate,
                  sensitivity=staged.sensitivity(result, panel), comparison=staged.compare(result, control, panel),
                  stress=stress, latest_targets={k: float(v) if np.isfinite(v) else None
                                                for k, v in result.signals.iloc[-1].items()})
    return report, result


def study(log: Journal, name: str, engine: Engine) -> None:
    """真实成交后才前进一级。每种方案一次预算，所有结果限训练复盘。"""
    ticket = Ticket(id=name, track='timing', title='分阶段恢复仓位 · 首笔时机与大小',
                    objective='固定 C 组入场、18% 止损和常规持仓规则。对比首次回补的时机与规模，'
                              '同时复核逐股收益、回撤和数据缺口影响。仅作训练诊断',
                    budget=len(PLANS), patience=len(PLANS))
    panel = engine.panel
    identity = _identity()
    with lock(log.folder(name) / 'runner.lock', block=False):
        if not (log.folder(name) / 'state.json').exists():
            log.create(ticket, engine.identity)
            with log.edit(name) as state:
                state['protocol'] = identity
                state['training_end'] = panel.close.index[-1]
                event(state, 'market', 'summary', f'{panel.close.index[0]} 至 {panel.close.index[-1]}，'
                      f'{panel.close.shape[1]} 只训练股。单边 {FEE:.2%}，缺线撤单，分段预热。')
        state = log.raw(name)
        if (state.get('protocol') != identity or state['snapshot'] != engine.identity
                or any(state[k] != v for k, v in ticket.model_dump().items())):
            raise RuntimeError('课题、逻辑或冻结输入有变，请另设编号')
        if state['inflight']:
            log.recover(name)
        if log.raw(name)['status'] != 'active':
            return

        inputs = staged.signals(panel)
        controls = {'States 87': _control(panel, timing.simulate(panel, engine.signals, FEE, sparse=True))}

        def reference(guard: bool) -> timing.Replay:
            raw = recovery.intents(panel, inputs.raw, inputs.band,
                                   recovery.Policy(guard, True), ticket.hard_stop)
            return timing.simulate(panel, raw, FEE, stop=ticket.hard_stop)

        controls['D'] = _control(panel, reference(True))
        control = reference(False)
        controls['C'] = _control(panel, control)
        for label, plan in PLANS[state['used']:]:
            if log.raw(name)['status'] != 'active':
                break
            version = log.start(name, Proposal(
                hypothesis=label, formula=f'staged(probe={plan.probe},confirm={plan.confirm})',
                summaries={'engineer': '每次开盘实际成交后才推进一级。四分之一仓用连续两次收盘高于'
                                       '当日 20 日均线加至半仓，半仓沿用 C 的趋势确认再加至满仓。'}))
            try:
                report, result = _evaluate(engine, inputs, ticket, controls, control, label, plan)
                if snapshot(engine.root) != engine.identity or _identity() != identity:
                    raise RuntimeError('执行期间代码或行情发生变化')
                report.update(engine=identity, snapshot=engine.identity, version=version)
                artifact = archive(log.folder(name) / version, report, panel, result)
                del result
                m, pair, ep = report['metrics'], report['comparison'], report['episodes']
                summary = (f"{label}。对 C 组 {pair['wins']} 胜、{pair['losses']} 负、{pair['ties']} 平。"
                           f"清仓 {m['exits']} 次，满仓前再止损 {ep['restopped']} 次。"
                           f"逐股回撤中位数 {pair['median_drawdown']:.2%}。")
                with log.edit(name) as update:
                    if update['status'] != 'cancelled':
                        event(update, 'analyst', 'summary', summary, version)
                log.finish(name, version, m, report['baseline'], ['固定机制对照，仅供诊断'] + report['gate_reasons'],
                           summary, artifact)
                LOGGER.info('%s %s 年化 %.2f%%', version, summary, m['annual'] * 100)
            except (ValueError, RuntimeError, OSError, ArithmeticError, TypeError) as exc:
                log.recover(name, f'中止该轮，已扣预算。错误类型 {type(exc).__name__}')
                raise


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=DEFAULT_ROOT)
    parser.add_argument('--id', default='staged-recovery')
    args = parser.parse_args()
    study(Journal(), args.id, Engine(args.root))
