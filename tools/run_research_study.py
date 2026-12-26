"""执行有界研究，允许 Codex 自动提案或通过本地计划提交实验。"""
import argparse
import json
import logging
from pathlib import Path
import signal
import sys

from evoquant.lab.agents import ask, propose
from evoquant.lab.control import Journal, Proposal, Ticket, event, lock
from evoquant.lab.data import DEFAULT_ROOT
from evoquant.lab.runner import Engine
from evoquant.lab.evaluation_v2.study import V2Engine, V2Ticket, context_for, protocol_for
from evoquant.research.inputs import fingerprint

LOGGER = logging.getLogger(__name__)


def desktop_reply(role: str, context: str) -> str:
    """桌面 Codex 通过标准输入逐角色返回一行，保持提案来源与 CLI 自动调用可区分。"""
    sys.stdout.write(json.dumps(dict(role=role, context=context), ensure_ascii=False) + '\n')
    sys.stdout.flush()
    line = sys.stdin.readline(8193)
    if not line.strip() or not line.endswith('\n') or len(line.encode()) > 8192:
        raise RuntimeError('桌面分派缺少完整回复或回复超长')
    return line.strip()


def timeout(*_) -> None:
    raise TimeoutError('本轮达到运行时限')


def candidates(state: dict, proposals: list[Proposal]) -> list[Proposal]:
    """重启时跳过已扣费版本，命令轮次只约束新候选。"""
    done = set(state['attempts'])
    pending = []
    for candidate in proposals:
        code = candidate.model_dump(exclude={'hypothesis', 'summaries'})
        version = fingerprint([state['snapshot'], state.get('protocol'), state['track'],
                               state['slot'], state['hard_stop'], code])[:20]
        if version not in done:
            done.add(version)
            pending.append(candidate)
    return pending


def run(args: argparse.Namespace) -> None:
    desktop = getattr(args, 'desktop', False)
    if desktop and args.action != 'auto':
        raise ValueError('--desktop 仅供 auto 模式使用')
    log = Journal()
    if args.action == 'list':
        LOGGER.info('%s', json.dumps(log.list(), ensure_ascii=False))
        return
    plan = json.loads(args.plan.read_bytes()) if args.plan else {}
    kind = V2Ticket if plan.get('ticket', {}).get('evaluation') == 'v2' else Ticket
    ticket = kind.model_validate(plan['ticket']) if 'ticket' in plan else None
    name = args.id or (ticket.id if ticket else None)
    if not name or (ticket and ticket.id != name):
        raise ValueError('需要唯一课题编号')
    if args.action == 'show':
        LOGGER.info('%s', log.read(name)['context'])
        return
    if args.action in {'guide', 'pause', 'resume', 'cancel'}:
        log.control(name, args.action, args.note.strip(), '本地操作')
        return
    if not ticket and not log.folder(name).exists():
        raise ValueError('新课题必须提供任务书')
    with lock(log.folder(name) / 'runner.lock', block=False):
        fresh = not (log.folder(name) / 'state.json').exists()
        if not fresh:
            state = log.raw(name)
            if state.get('portfolio_rebalance'):
                raise ValueError('调仓课题使用 tools/run_portfolio_rebalance.py 接续')
            if state.get('portfolio_study'):
                raise ValueError('多目标组合课题使用 tools/run_portfolio_exploration.py 接续')
            if state.get('exploration'):
                raise RuntimeError('L3+ 课题使用 tools/run_timing_exploration.py 接续')
            if ticket and (state.get('evaluation') != getattr(ticket, 'evaluation', None) or
                           any(state.get(k) != v for k, v in ticket.model_dump().items())):
                raise ValueError('已有任务书不可改写，请另建课题')
            if state['inflight']:
                log.recover(name)
            if log.raw(name)['status'] != 'active':
                LOGGER.info('当前状态 %s', log.raw(name)['status'])
                return
        v2 = isinstance(ticket, V2Ticket) if fresh else state.get('evaluation') == 'v2'
        engine = (V2Engine if v2 else Engine)(args.root, args.history)
        if fresh:
            engine.register(log, ticket)
        if args.action == 'init':
            return
        prepared = [Proposal.model_validate(row) for row in plan.get('proposals', [])]
        if args.action == 'run' and not prepared:
            raise ValueError('计划缺少候选列表')
        state = log.raw(name)
        if state['snapshot'] != engine.identity or state['protocol'] != protocol_for(state):
            raise RuntimeError('数据或协议已变化，请另建课题')
        prepared = candidates(state, prepared)
        for _ in range(args.rounds):
            s = log.read(name)
            if s['status'] != 'active':
                break
            if args.action == 'auto':
                try:
                    if desktop:
                        proposal = propose(log, name, desktop_reply, driver='codex-desktop')
                    else:
                        proposal = propose(log, name)
                except (ValueError, RuntimeError) as exc:
                    with log.edit(name) as update:
                        if update['status'] == 'active':
                            event(update, 'lead', 'failed', '自动提案中断，请检查模型或提案格式后续跑')
                    raise RuntimeError('自动提案未完成，本轮未扣预算') from exc
            else:
                if not prepared:
                    break
                proposal = prepared.pop(0)
            try:
                signal.signal(signal.SIGALRM, timeout)
                signal.alarm(360)
                version = engine.execute(log, name, proposal)
            except ValueError as exc:
                if str(exc) == '重复候选' and args.action == 'run':
                    continue
                raise
            finally:
                signal.alarm(0)
            state = log.read(name)
            LOGGER.info('%s · %s · %s', name, version, state['status'])
            if args.action == 'auto' and state['status'] in ('active', 'locked', 'no_candidate'):
                summary = (desktop_reply if desktop else ask)('analyst', context_for(state))[:800]
                with log.edit(name) as update:
                    event(update, 'analyst', 'insight', summary, version)
                    update['memory'].append(summary)
        LOGGER.info('研究状态 %s', log.raw(name)['status'])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['init', 'run', 'auto', 'show', 'list', 'guide',
                                           'pause', 'resume', 'cancel'])
    parser.add_argument('--plan', type=Path)
    parser.add_argument('--id')
    parser.add_argument('--rounds', type=int, default=100)
    parser.add_argument('--desktop', action='store_true', help='由当前桌面 Codex 会话逐角色接续')
    parser.add_argument('--note', default='')
    parser.add_argument('--root', type=Path, default=DEFAULT_ROOT)
    parser.add_argument('--history', type=Path)
    args = parser.parse_args()
    if not 1 <= args.rounds <= 100 or len(args.note) > 1000:
        parser.error('轮次为 1 至 100，引导不超过 1000 字')
    logging.basicConfig(level=logging.INFO, format='%(message)s')
    try:
        run(args)
    except (ValueError, KeyError, RuntimeError, OSError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
