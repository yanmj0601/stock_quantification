"""独立审计 V2，提出或复验候选 V3，只在训练重评目录保存报告。"""
from argparse import ArgumentParser
import logging
from pathlib import Path

from evoquant.lab.agents import DRIVER
from evoquant.lab.control import Journal
from evoquant.lab.data import DEFAULT_ROOT, snapshot
from evoquant.lab.evaluation_v2.batch import _inventory, evaluate
from evoquant.lab.evaluator import Plan, audit, compare, propose, write_report
from evoquant.lab.runner import Engine, protocol
from evoquant.research.inputs import fingerprint

LOGGER = logging.getLogger(__name__)


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--lab', type=Path, help='课题根目录，默认沿用 EVOQUANT_LAB_ROOT')
    parser.add_argument('--root', type=Path, default=DEFAULT_ROOT, help='冻结训练窗口')
    parser.add_argument('--history', type=Path, help='与课题一致的可选时点资料')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--plan', type=Path, help='复验已冻结 JSON，不调用模型')
    mode.add_argument('--desktop', action='store_true', help='通过标准输入输出由当前 Codex 设计')
    args = parser.parse_args()
    plan = Plan.model_validate_json(args.plan.read_bytes()) if args.plan else None
    driver = 'replay' if plan else 'codex-desktop' if args.desktop else DRIVER
    log = Journal(args.lab)
    data = evaluate(Engine(args.root, args.history), log)
    if plan is None:
        plan = propose(audit(data), desktop=args.desktop)
    report = compare(data, plan, driver)
    if (fingerprint(_inventory(log)) != data['inventory'] or protocol() != data['protocol']
            or snapshot(args.root, args.history) != data['snapshot']):
        raise RuntimeError('评价期间训练清单、快照或协议变化，停止出榜')
    folder = write_report(log.root, report)
    LOGGER.info('评价体系研究员 · %s · 单股 %d，组合 %d，候选报告 %s',
                driver, len(report['rows']), len(report['portfolio']), folder)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    main()
