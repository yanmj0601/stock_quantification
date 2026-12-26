"""运行或控制本机单股持续研究。空闲时不加载行情或调用 Codex。"""
from argparse import ArgumentParser
import getpass
import json
import logging
from pathlib import Path

from evoquant.lab.campaign import Campaign, Plan
from evoquant.lab.control import Journal
from evoquant.lab.data import DEFAULT_ROOT
from evoquant.lab.evaluation_v2.study import V2Engine

DEFAULT_PLAN = Path('configs/lab/timing-campaign.json')
LOGGER = logging.getLogger(__name__)


def main(argv: list[str] | None = None) -> None:
    parser = ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    run = commands.add_parser('run')
    run.add_argument('--plan', type=Path, default=DEFAULT_PLAN)
    run.add_argument('--rounds', type=int, help='本次最多执行多少轮，不增加计划配额')
    for action in ('show', 'pause', 'resume', 'guide', 'cancel'):
        cmd = commands.add_parser(action)
        cmd.add_argument('--id', required=True)
        if action != 'show':
            cmd.add_argument('--note', default='', required=action == 'guide')
    args = parser.parse_args(argv)
    log = Journal()
    if args.action == 'run':
        plan = Plan.model_validate_json(args.plan.read_bytes())
        campaign = Campaign(log, plan.id)
        if campaign.ready(plan):
            campaign.run(plan, V2Engine(DEFAULT_ROOT), limit=args.rounds)
        return
    campaign = Campaign(log, args.id)
    if args.action != 'show':
        campaign.control(args.action, args.note, getpass.getuser())
    LOGGER.info('%s', json.dumps(campaign.describe(), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    main()
