"""只读完整封存的调仓专项，单独诊断代表版本的机制与调仓日历。"""
from argparse import ArgumentParser
import json
import logging
from pathlib import Path
from statistics import fmean, pstdev

from evoquant.lab.control import Journal
from evoquant.lab.data import DEFAULT_ROOT, load
from evoquant.lab.portfolio_rebalance.driver import Session
from evoquant.lab.portfolio_rebalance.models import Plan, Rule
from evoquant.research.inputs import digest, fingerprint, save

if __package__:
    from .audit_portfolio_rebalance import collect, paired
else:
    from audit_portfolio_rebalance import collect, paired

LOGGER = logging.getLogger(__name__)


def contrasts(rule: Rule) -> dict[str, Rule]:
    """只撤去一个机制。取消事件时一并关闭仅对事件生效的检查和延留。"""
    changes = {}
    if rule.batches > 1:
        changes["取消分批"] = dict(mode="event" if rule.mode == "hybrid" else "periodic", batches=1)
    if rule.mode in {"event", "hybrid"}:
        changes["取消事件"] = dict(mode="staggered" if rule.batches > 1 else "periodic",
                                  review=1, trend_days=0)
    if rule.trend_days:
        changes["取消均线延留"] = dict(trend_days=0)
    if rule.defense == "blended":
        changes["只用标准保护"] = dict(defense="standard")
        changes["只用分档保护"] = dict(defense="staged")
    return {name: Rule.model_validate(rule.model_dump() | delta) for name, delta in changes.items()}


def calendar_summary(rule: Rule, phases: list[dict], days: int) -> dict:
    """按首次决策相对轮换间隔的余数分组，保留不同建仓日的差异。"""
    step = rule.rebalance // rule.batches
    calendars = []
    for i in range(step):
        group = phases[i::step]
        calendars.append(dict(offsets=[p["offset"] for p in group],
                              mean_annual=fmean(p["metrics"]["annual"] for p in group),
                              worst_drawdown=max(p["metrics"]["max_drawdown"] for p in group),
                              mean_double=fmean(p["annual_double"] for p in group)))
    return dict(calendars=calendars, annual_sd=pstdev(p["metrics"]["annual"] for p in phases),
                unsettled_count=sum(p["metrics"]["unsettled"] > 0 for p in phases),
                cash_annual=fmean((1+p["metrics"]["zero_recovery_return"])**(252/days)-1
                                  for p in phases))


def diagnose(report: dict, session: Session) -> dict:
    session.verify()
    if report["protocol"] != session.protocol or report["snapshot"] != session.snapshot_id:
        raise ValueError("专项与诊断输入不一致")
    if session.controls != report["controls"]:
        raise ValueError("调仓对照无法复现")
    entries = {**report["controls"], **{r["label"]: r for r in report["rows"]}}
    days = len(session.book.days)
    summaries = {k: calendar_summary(Rule.model_validate(v["strategy"]), v["phases"], days)
                 for k, v in entries.items()}
    checks = {}
    for label in sorted(set(report["representatives"].values()) - {None}):
        row = entries[label]
        rule = Rule.model_validate(row["strategy"])
        if session.replay(rule)["phases"] != row["phases"]:
            raise ValueError(f"{label} 完整起点回放与归档不一致")
        checks[label] = {}
        for name, control in contrasts(rule).items():
            phases = session.replay(control)["phases"]
            checks[label][name] = dict(strategy=control.model_dump(), phases=phases,
                                       summary=session.evaluate(phases)["summary"],
                                       original_minus_control=paired(row["phases"], phases))
            LOGGER.info("完成 %s 独立复算 · %s", label, name)
    session.verify()
    return dict(source=fingerprint(report), protocol=session.protocol, script=digest(Path(__file__)),
                days=days, summaries=summaries, checks=checks, research_only=True, data_eligible=False)


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, default=Path("configs/lab/portfolio-rebalance.json"))
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    args = parser.parse_args()
    log = Journal()
    report = collect(log, Plan.model_validate_json(args.plan.read_bytes()), args.root)
    result = diagnose(report, Session(load(args.root), report["snapshot"], args.root))
    path = log.root / "evaluations" / "portfolio-rebalance" / fingerprint(result)[:20] / "调仓机制诊断.json"
    if not path.exists():
        save(path, result)
    elif json.loads(path.read_bytes()) != result:
        raise RuntimeError("已存在的机制诊断与重算结果不一致")
    LOGGER.info("完成封存后机制诊断 %s", path)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    main()
