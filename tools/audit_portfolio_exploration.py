"""三组全部封存后独立复核组合训练结果。新增对照不传回提案或排名。"""
from argparse import ArgumentParser
import logging
from pathlib import Path

import numpy as np

from evoquant.lab.control import Journal
from evoquant.lab.data import DEFAULT_ROOT, load, snapshot
from evoquant.lab.evaluation_v2.batch import verified_report
from evoquant.lab.portfolio_exploration.driver import Session
from evoquant.lab.portfolio_exploration.models import Experiment, Strategy
from evoquant.lab.portfolio_exploration.policy import STYLES, encode
from evoquant.lab.portfolio_exploration.scoring import evaluate
from evoquant.research.inputs import digest, fingerprint, save

LOGGER = logging.getLogger(__name__)


def rolling(report: dict, horizon: int = 252) -> dict:
    """同长度历史重叠区间累计收益差，仅用于描述训练稳定性。"""
    def returns(key: str) -> np.ndarray:
        path = np.array([report["config"]["initial_cash"], *[r[key] for r in report["curve"]]])
        return path[horizon:] / path[:-horizon] - 1

    excess = returns("equity") - returns("spy")
    return dict(count=len(excess), win_rate=float((excess > 0).mean()) if len(excess) else None,
                worst=float(excess.min()) if len(excess) else None)


def sealed(states: list[dict]) -> bool:
    return (len(states) == 3 and {s["portfolio_study"]["group"] for s in states} == set("ABC")
            and len({s["portfolio_study"]["experiment"] for s in states}) == 1
            and all(s["status"] == "no_candidate" and not s["inflight"] and
                    s["used"] == s["budget"] == len(s["rounds"]) for s in states))


def finalists(rows: list[dict]) -> dict:
    pool = [r for r in rows if r["passed"]]
    return {key: max(pool, key=lambda r: r["scores"][key])["label"] if pool else None
            for key in STYLES}


def collect(log: Journal, plan: Experiment, session: Session) -> dict:
    states = [log.raw(f"{plan.id}-{g}") for g in "abc"]
    if not sealed(states):
        raise ValueError("仅允许三组共同计划均完整结束后核对")
    rows, seen, by_group = [], {}, {}
    for state in states:
        info = state["portfolio_study"]
        group, seed = info["group"], info["seed"]
        run_id = fingerprint([plan.model_dump(), session.protocol, session.snapshot_id, seed])
        if run_id != info["experiment"] or state["protocol"] != session.protocol or state["selected"]:
            raise ValueError("计划、起点、协议或诊断状态不一致")
        by_group[group] = {k: (f"{group}{i}" if i else None)
                           for k, i in info["champions"].items()}
        for n, r in enumerate(state["rounds"], 1):
            doc = verified_report(log, state, r, session.snapshot_id)
            node = r["node"]
            ev = evaluate(doc, session.baseline, max_drawdown=plan.max_drawdown,
                          min_improvement=plan.min_improvement)
            behavior = encode(doc).behavior
            if (doc["eligible"] or r["qualified"] or not doc["research_only"]
                    or node["n"] != n or node["evaluation"] != ev or node["behavior"] != behavior
                    or doc["strategy"] != r["strategy"] or doc["baseline"] != session.baseline):
                raise ValueError("组合归档与重评不一致")
            label = f"{group}{n}"
            rows.append(dict(label=label, study=state["id"], version=r["version"], artifact=r["artifact"],
                             mode=node["mode"], style=node["style"], parents=node["parents"],
                             strategy=doc["strategy"], hypothesis=doc["hypothesis"],
                             metrics=doc["metrics"], risk=doc["risk"], rolling=rolling(doc),
                             folds=doc["folds"], similarity=node["similarity"], improved=node["improved"],
                             behavior=behavior, duplicate_of=seen.get(behavior), **ev))
            seen.setdefault(behavior, label)
    return dict(snapshot=session.snapshot_id, protocol=session.protocol,
                audit_code=digest(Path(__file__)), plan=plan.model_dump(),
                seed=seed, rows=rows, unique=len(seen), representatives=finalists(rows),
                by_group=by_group)


def scenarios(interval: int) -> list[dict]:
    """检查所有调仓相位，另做五次固定随机种子的同规则排序。"""
    return [dict(offset=i) for i in range(interval)] + [dict(random_seed=i) for i in range(5)]


def sensitivity(session: Session, strategy: Strategy, expected: str) -> list[dict]:
    """先复现实测路径，再独立做错开调仓和随机排序对照。"""
    results = []
    for options in scenarios(strategy.rebalance):
        report = session.replay(strategy, **options)
        if options == {"offset": 0} and encode(report).behavior != expected:
            raise ValueError("原方案路径未能复现")
        results.append(dict(**options, metrics=report["metrics"], rolling=rolling(report),
                            annual_double=report["stress"]["double"]["annual"],
                            matched_annual=report["matched_annual"]))
    return results


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, default=Path("configs/lab/portfolio-l3.json"))
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--stress", action="store_true", help="复现起点和所选代表并补充偏移及随机排序")
    args = parser.parse_args()
    plan = Experiment.model_validate_json(args.plan.read_bytes())
    log = Journal()
    identity = snapshot(args.root)
    session = Session(load(args.root), identity, args.root)
    report = collect(log, plan, session)
    if args.stress:
        checks = {"R0": report["seed"]}
        for representatives in [report["representatives"], *report["by_group"].values()]:
            for label in representatives.values():
                if label is not None:
                    checks[label] = next(r for r in report["rows"] if r["label"] == label)
        report["stress"] = {}
        for label, row in checks.items():
            LOGGER.info("复现并核对 %s", label)
            strategy = Strategy.model_validate(row["strategy"])
            report["stress"][label] = sensitivity(session, strategy, row["behavior"])
    session.verify()
    out = log.root / "evaluations" / "portfolio" / fingerprint(report)[:20] / "三组复核.json"
    save(out, report, replace=True)
    LOGGER.info("仅研究诊断，共 %d 条不同账户路径，%s。%s",
                report["unique"], report["representatives"], out)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    main()
