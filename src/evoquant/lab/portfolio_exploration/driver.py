"""组合专用执行协议。只并发提案，每个账户单独结算，固定池永远只做诊断。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from functools import cached_property
import json
import logging
from pathlib import Path
from typing import Callable

from evoquant.research.inputs import digest, fingerprint
from ..agents import DRIVER, _invoke
from ..artifacts import archive
from ..control import Journal, Ticket, event, lock
from ..data import Panel, reference, snapshot
from ..evaluation_v2.batch import verified_report
from ..portfolio import run as default_portfolio
from ..runner import protocol, reference_targets
from .engine import simulate
from .models import Experiment, Idea, Strategy
from .policy import TRACKS, attribute, champions, encode, schedule
from .proposals import propose, strategy_key
from .scoring import evaluate

LOGGER = logging.getLogger(__name__)


def identity() -> str:
    here = Path(__file__).parent
    paths = [*here.glob("*.py"), here.parent / "agents.py", here.parent / "artifacts.py",
             here.parents[1] / "services" / "research_panel.py"]
    return fingerprint([protocol({"track": "portfolio"}), {p.name: digest(p) for p in paths}, DRIVER])


class Session:
    """各组共享不可变训练面板，不向提案器共享其他组的结果。"""

    def __init__(self, panel: Panel, snapshot_id: str, root: Path | None = None):
        self.panel, self.snapshot_id, self.root = panel, snapshot_id, root
        self.protocol = identity()
        self.verify()

    def verify(self) -> None:
        if self.protocol != identity() or (self.root and snapshot(self.root) != self.snapshot_id):
            raise RuntimeError("组合研究期间协议或输入发生变化，停止本次运行")

    @cached_property
    def baseline(self) -> dict:
        return default_portfolio(self.panel)["metrics"]

    @cached_property
    def signals(self):
        if not self.root:
            raise ValueError("缺少正式冻结输入，不能叠加 States 87")
        return reference_targets(self.panel, reference(self.panel, self.root))

    def replay(self, strategy: Strategy, **options) -> dict:
        return simulate(self.panel, strategy, self.signals if strategy.overlay else None, **options)


def _evaluate(plan: Experiment, session: Session, strategy: Strategy) -> tuple[dict, dict]:
    report = session.replay(strategy)
    report.update(baseline=session.baseline, snapshot=session.snapshot_id,
                  engine=session.protocol, research_only=True)
    result = evaluate(report, session.baseline, max_drawdown=plan.max_drawdown,
                      min_improvement=plan.min_improvement)
    report["portfolio_evaluation"] = result
    return report, result


def _node(report: dict, n: int, hypothesis: str, step: dict) -> dict:
    return dict(n=n, hypothesis=hypothesis, strategy=report["strategy"],
                evaluation=report["portfolio_evaluation"], metrics=report["metrics"],
                attribution=report["attribution"], folds=report["folds"], **step)


def _seed(plan: Experiment, session: Session) -> tuple[dict, object]:
    doc, _ = _evaluate(plan, session, plan.seed)
    encoded = encode(doc)
    row = _node(doc, 0, "共同对照，不消耗新候选预算",
                dict(mode="起点", parents=[], style="balanced"))
    row.update(credit=0., unique=True, behavior=encoded.behavior)
    session.verify()
    return row, encoded


def _prepare(log: Journal, name: str, group: str, plan: Experiment, session: Session,
             seed: dict, encoded: object) -> list:
    ticket = Ticket(id=name, track="portfolio", title=f"组合多目标 · {group} {TRACKS[group]}",
                    objective=plan.objective, budget=plan.budget, patience=plan.budget,
                    max_drawdown=plan.max_drawdown, min_improvement=plan.min_improvement)
    experiment = fingerprint([plan.model_dump(), session.protocol, session.snapshot_id, seed])
    if not (log.folder(name) / "state.json").exists():
        log.create(ticket, session.snapshot_id)
        with log.edit(name) as state:
            state.update(protocol=session.protocol, training_end=session.panel.close.index[-1],
                         attempts=[strategy_key(plan.seed)], portfolio_study=dict(
                             group=group, experiment=experiment, seed=seed, calls=[],
                             champions=champions([seed])))
            event(state, "lead", "summary", "固定训练池仅供诊断。各组独立，三种风格分别记录，不锁定。")
    s = log.raw(name)
    info = s.get("portfolio_study", {})
    if (info.get("experiment") != experiment or info.get("group") != group or info["seed"] != seed
            or s["snapshot"] != session.snapshot_id or s["protocol"] != session.protocol
            or any(s[k] != v for k, v in ticket.model_dump().items())):
        raise ValueError("课题计划、协议或训练快照不一致，请另建编号")
    if s["inflight"]:
        log.recover(name)
    cache, nodes = [encoded], [seed]
    for r in s["rounds"]:
        doc = verified_report(log, s, r, session.snapshot_id)
        item = encode(doc)
        expected = schedule(group, nodes)
        node = _node(doc, len(nodes), doc["hypothesis"], expected)
        node.update(attribute(node, nodes, item, cache))
        version = fingerprint([experiment, group, doc["strategy"]])[:20]
        if (r["node"] != node or r["version"] != version or r["strategy"] != doc["strategy"]
                or r["qualified"] or not doc["research_only"] or doc["eligible"]):
            raise ValueError("组合提案或行为归因与归档不一致")
        nodes.append(node)
        cache.append(item)
    return cache


def _submit(log: Journal, state: dict, plan: Experiment, session: Session,
            nodes: list[dict], step: dict, idea: Idea, cache: list) -> None:
    name = state["id"]
    info = state["portfolio_study"]
    strategy = idea.strategy.model_dump()
    key = strategy_key(idea.strategy)
    version = fingerprint([info["experiment"], info["group"], strategy])[:20]
    session.verify()
    with log.edit(name) as current:
        if current["status"] != "active" or current["updated_at"] != state["updated_at"]:
            return
        if current["inflight"] or current["used"] >= current["budget"] or key in current["attempts"]:
            raise RuntimeError("重复提案或预算已耗尽")
        current["used"] += 1
        current["attempts"].append(key)
        current["inflight"] = dict(version=version, **idea.model_dump())
        event(current, "lead", "summary", f"{step['mode']} · {step['style']} · 父版本 {step['parents']}", version)
        event(current, "portfolio", "hypothesis", idea.hypothesis, version)
    try:
        doc, evaluation = _evaluate(plan, session, idea.strategy)
        doc.update(version=version, hypothesis=idea.hypothesis, dispatch=step)
        item = encode(doc)
        node = _node(doc, len(nodes), idea.hypothesis, step)
        node.update(attribute(node, nodes, item, cache))
        session.verify()
        artifact = archive(log.folder(name) / version, doc, None, None)
        m = doc["metrics"]
        scores = evaluation["scores"]
        result = (f"第{node['n']}轮 · {step['mode']} · 年化 {m['annual']:.2%}，回撤 {m['max_drawdown']:.2%}，"
                  f"进攻 {scores['growth']:.2f}，均衡 {scores['balanced']:.2f}，稳健 {scores['defensive']:.2f}，"
                  f"最相近 R{node['nearest']}，相似度 {node['similarity']:.1%}。"
                  + ("通过数值诊断" if evaluation["passed"] else "、".join(evaluation["reasons"])))
        with log.edit(name) as current:
            if current["inflight"]["version"] != version:
                raise RuntimeError("组合课题执行轮次不一致")
            current["inflight"] = None
            if current["status"] == "cancelled":
                return
            current["rounds"].append(dict(
                version=version, hypothesis=idea.hypothesis, strategy=strategy,
                changes=json.dumps(strategy, ensure_ascii=False), artifact=artifact,
                metrics=m, baseline=session.baseline, qualified=False, rank=[], node=node,
                reasons=[*evaluation["reasons"], *evaluation["limitations"]]))
            current["stale"] = 0 if node["improved"] else current["stale"] + 1
            current["portfolio_study"]["champions"] = champions([*nodes, node])
            current["memory"].append(result)
            event(current, "analyst", "result", result, version)
        cache.append(item)
        LOGGER.info("%s %s", name, result)
    except (ValueError, OSError, RuntimeError, ArithmeticError, TypeError, KeyError) as exc:
        log.recover(name, f"本轮中断 · {type(exc).__name__}")
        raise


def run(plan: Experiment, log: Journal, session: Session, rounds: int,
        groups: str = "ABC", model: Callable = _invoke) -> None:
    if groups not in ("A", "B", "C", "ABC") or not 1 <= rounds <= 100:
        raise ValueError("组别或轮数超出范围")
    names = {f"{plan.id}-{g.lower()}": g for g in groups}
    errors = []
    with ExitStack() as stack:
        for name in names:
            stack.enter_context(lock(log.folder(name) / "runner.lock", block=False))
        seed, encoded = _seed(plan, session)
        caches = {name: _prepare(log, name, group, plan, session, seed, encoded)
                  for name, group in names.items()}
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=len(names)))
        pending = {}

        def dispatch(name: str) -> None:
            s = log.raw(name)
            if s["status"] != "active":
                return
            nodes = [seed, *[r["node"] for r in s["rounds"]]]
            step = schedule(names[name], nodes)
            job = pool.submit(propose, log, s, nodes, step, session.panel, model)
            pending[name] = (job, s, nodes, step)

        for name in names:
            dispatch(name)
        for turn in range(rounds):
            for name in names:
                if name not in pending:
                    continue
                job, state, nodes, step = pending.pop(name)
                try:
                    idea = job.result()
                    if idea is None:
                        continue
                    _submit(log, state, plan, session, nodes, step, idea, caches[name])
                    if turn + 1 < rounds:
                        dispatch(name)
                except (RuntimeError, ValueError, OSError, ArithmeticError) as exc:
                    errors.append(f"{name} {exc}")
                    LOGGER.exception("本组停止，其他组继续 %s", name)
            if not pending:
                break
    if errors:
        raise RuntimeError("；".join(errors))
