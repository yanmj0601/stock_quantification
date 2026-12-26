"""运行固定训练池组合多目标研究或单独复核历史组合。"""
from argparse import ArgumentParser
import logging
from pathlib import Path

from evoquant.lab.control import Journal
from evoquant.lab.data import DEFAULT_ROOT, load, snapshot
from evoquant.lab.portfolio_exploration.driver import Session, run
from evoquant.lab.portfolio_exploration.models import Experiment
from evoquant.lab.portfolio_exploration.scoring import reassess
from evoquant.research.inputs import fingerprint, save

LOGGER = logging.getLogger(__name__)


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, default=Path("configs/lab/portfolio-l3.json"))
    parser.add_argument("--group", choices=["ABC", "A", "B", "C"], default="ABC")
    parser.add_argument("--rounds", type=int, default=100, help="本次每组最多追加轮数")
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--reassess", action="store_true", help="只读复核原四份组合报告，不调用模型")
    args = parser.parse_args()
    log = Journal()
    if args.reassess:
        rows = reassess(log.root)
        out = log.root / "evaluations" / "portfolio" / fingerprint(rows)[:20] / "历史重评.json"
        save(out, dict(rows=rows), replace=True)
        LOGGER.info("已独立核对 %d 份归档，详见 %s", len(rows), out)
        return
    plan = Experiment.model_validate_json(args.plan.read_bytes())
    identity = snapshot(args.root)
    session = Session(load(args.root), identity, args.root)
    LOGGER.info("训练面板 %s，组合协议 %s", session.panel.close.shape, session.protocol[:16])
    run(plan, log, session, args.rounds, args.group)
    for group in args.group:
        state = log.raw(f"{plan.id}-{group.lower()}")
        LOGGER.info("%s %s，完成 %d 轮。各风格诊断代表 %s", state["id"], state["status"],
                    len(state["rounds"]), state["portfolio_study"]["champions"])


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    main()
