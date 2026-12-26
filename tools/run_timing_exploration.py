"""按同一个冻结起点执行 L3+ 单股三组对照。重复运行从各自的课题状态接续。"""
from argparse import ArgumentParser
import json
import logging
from pathlib import Path

from evoquant.lab.control import Journal
from evoquant.lab.data import DEFAULT_ROOT
from evoquant.lab.evaluation_v2.study import V2Engine
from evoquant.lab.exploration.driver import Experiment, run


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--plan', type=Path, default=Path('configs/lab/l3-timing.json'))
    parser.add_argument('--root', type=Path, default=DEFAULT_ROOT)
    parser.add_argument('--history', type=Path)
    parser.add_argument('--group', choices=['A', 'B', 'C', 'ABC'], default='ABC')
    parser.add_argument('--rounds', type=int, default=100, help='本次每组追加的轮次上限')
    args = parser.parse_args()
    if not 1 <= args.rounds <= 100:
        parser.error('每组轮次须在 1 至 100 之间')
    plan = Experiment.model_validate(json.loads(args.plan.read_bytes()))
    run(plan, Journal(), V2Engine(args.root, args.history), args.rounds, args.group)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    main()
