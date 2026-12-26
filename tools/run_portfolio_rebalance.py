"""重算 A5、A6 并运行固定池调仓研究。各组仅使用本组训练反馈。"""
from argparse import ArgumentParser
from concurrent.futures import ProcessPoolExecutor
import logging
from multiprocessing import get_context
from pathlib import Path

from evoquant.lab.control import Journal
from evoquant.lab.data import DEFAULT_ROOT, load, snapshot
from evoquant.lab.portfolio_rebalance.driver import Session, run
from evoquant.lab.portfolio_rebalance.models import Plan

LOGGER = logging.getLogger(__name__)


def execute(root: Path, plan: Plan, group: str, rounds: int, identity: str) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    session = Session(load(root), identity, root)
    log = Journal()
    LOGGER.info("%s 组训练面板 %s，调仓协议 %s", group, session.panel.close.shape, session.protocol[:16])
    run(plan, log, session, group, rounds)
    s = log.raw(f"{plan.id}-{group.lower()}")
    LOGGER.info("%s %s，共 %d 轮。诊断代表 %s", s["id"], s["status"], len(s["rounds"]),
                s["portfolio_rebalance"]["champions"])


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, default=Path("configs/lab/portfolio-rebalance.json"))
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--rounds", type=int, default=100, choices=range(1, 101), metavar="N",
                        help="本次每组最多追加轮数，受计划预算限制")
    parser.add_argument("--group", choices=["A", "B", "C", "ABC"], default="ABC")
    args = parser.parse_args()
    plan = Plan.model_validate_json(args.plan.read_bytes())
    identity = snapshot(args.root)
    if args.group != "ABC":
        execute(args.root, plan, args.group, args.rounds, identity)
        return
    with ProcessPoolExecutor(max_workers=3, mp_context=get_context("spawn")) as pool:
        jobs = [pool.submit(execute, args.root, plan, g, args.rounds, identity) for g in args.group]
        for job in jobs:
            job.result()


if __name__ == "__main__":
    main()
