"""组合调仓专项。每个提案完成全部起点和费用情景后，才向本组返回统计。"""
from functools import cached_property
import json
import logging
from pathlib import Path
from typing import Callable

from evoquant.research.inputs import digest, fingerprint
from ..agents import _invoke
from ..artifacts import archive
from ..control import Journal, Ticket, event, lock
from ..data import Panel, snapshot
from ..evaluation_v2.batch import verified_report
from ..portfolio_exploration.driver import identity as parent_protocol
from ..portfolio_exploration.policy import STYLES, champions
from .engine import Book
from .models import NAMES, TRACKS, Idea, Plan, Rule
from .proposals import propose, version
from .scoring import COUNT, evaluate

LOGGER = logging.getLogger(__name__)
TITLES = {"A": "定期与分批", "B": "事件与延留", "C": "分批叠加事件"}


def identity() -> str:
    files = Path(__file__).parent.glob("*.py")
    return fingerprint([parent_protocol(), {p.name: digest(p) for p in files}])


class Session:
    def __init__(self, panel: Panel, snapshot_id: str, root: Path | None = None):
        self.panel, self.snapshot_id, self.root = panel, snapshot_id, root
        self.protocol = identity()
        self.verify()

    def verify(self) -> None:
        if self.protocol != identity() or (self.root and snapshot(self.root) != self.snapshot_id):
            raise RuntimeError("调仓研究协议或训练快照发生变化")

    @cached_property
    def book(self) -> Book:
        return Book(self.panel)

    def replay(self, rule: Rule, *, detail: bool = False) -> dict:
        phases = []
        for offset in range(COUNT):
            normal = self.book.replay(rule, offset, trace=detail and offset == 0)
            double = self.book.replay(rule, offset, cost_scale=2.)["metrics"]
            phases.append(dict(offset=offset, metrics=normal["metrics"], annual_double=double["annual"]))
            if offset == 0:
                doc = normal
                if detail:
                    zero = self.book.replay(rule, 0, cost_scale=0.)["metrics"]
                    doc["stress"] = dict(double=double, zero=zero)
        doc["phases"] = phases
        return doc

    @cached_property
    def controls(self) -> dict:
        refs = {}
        for name, rule in (("A5", Rule()), ("A6", Rule(defense="staged"))):
            refs[name] = dict(strategy=rule.model_dump(), phases=self.replay(rule)["phases"])
        for ref in refs.values():
            ref["evaluation"] = evaluate(ref["phases"], refs["A5"]["phases"], refs["A6"]["phases"])
        self.verify()
        return refs

    def evaluate(self, phases: list[dict]) -> dict:
        return evaluate(phases, self.controls["A5"]["phases"], self.controls["A6"]["phases"])


def _node(doc: dict, nodes: list[dict], controls: dict) -> dict:
    behavior = fingerprint(doc["phases"])
    unique = (all(node["behavior"] != behavior for node in nodes)
              and all(fingerprint(ref["phases"]) != behavior for ref in controls.values()))
    return dict(n=len(nodes)+1, style=STYLES[(doc["attempt"]-1) % len(STYLES)],
                mode=NAMES[doc["strategy"]["mode"]], unique=unique, behavior=behavior,
                evaluation=doc["portfolio_evaluation"], metrics=doc["metrics"])


def prepare(log: Journal, name: str, group: str, plan: Plan, session: Session) -> None:
    ticket = Ticket(id=name, track="portfolio", title=f"组合调仓 · {group} {TITLES[group]}",
                    objective=plan.objective, budget=plan.budget, patience=plan.budget)
    refs = session.controls
    experiment = fingerprint([plan.model_dump(), session.protocol, session.snapshot_id, refs])
    if not (log.folder(name) / "state.json").exists():
        log.create(ticket, session.snapshot_id)
        with log.edit(name) as state:
            state.update(protocol=session.protocol, training_end=session.panel.close.index[-1],
                         portfolio_rebalance=dict(group=group, experiment=experiment, controls=refs,
                                                  calls=[], champions=champions([])))
            event(state, "lead", "summary", "已从训练行情重算 A5、A6。比较 20 个起点，固定池结果禁止锁定。")
    state = log.raw(name)
    info = state.get("portfolio_rebalance", {})
    if (info.get("experiment") != experiment or info.get("controls") != refs or info.get("group") != group
            or state["snapshot"] != session.snapshot_id or state["protocol"] != session.protocol
            or state["used"] != len(state["attempts"]) or state["selected"]
            or any(state[k] != v for k, v in ticket.model_dump().items())):
        raise ValueError("调仓计划、协议或输入不一致，请另建编号")
    nodes = []
    for row in state["rounds"]:
        doc = verified_report(log, state, row, session.snapshot_id)
        node = _node(doc, nodes, refs)
        if (row["node"] != node or row["strategy"] != doc["strategy"] or row["hypothesis"] != doc["hypothesis"]
                or version(info, doc["strategy"]) != row["version"] or doc["strategy"]["mode"] not in TRACKS[group]
                or not 1 <= doc["attempt"] <= state["used"] or state["attempts"][doc["attempt"]-1] != row["version"]
                or doc["portfolio_evaluation"] != session.evaluate(doc["phases"])
                or doc["metrics"] != doc["phases"][0]["metrics"] or row["qualified"]
                or doc["eligible"] or not doc["research_only"]):
            raise ValueError("调仓研究摘要与归档不一致")
        nodes.append(node)
    if info["champions"] != champions(nodes):
        raise ValueError("组内风格代表与归档不一致")
    if state["inflight"]:
        log.recover(name)


def _submit(log: Journal, state: dict, session: Session, idea: Idea) -> None:
    name = state["id"]
    strategy = idea.strategy.model_dump()
    key = version(state["portfolio_rebalance"], strategy)
    session.verify()
    with log.edit(name) as current:
        if current["status"] != "active" or current["updated_at"] != state["updated_at"]:
            return
        if current["inflight"] or current["used"] >= current["budget"] or key in current["attempts"]:
            raise RuntimeError("重复提案或预算已耗尽")
        current["used"] += 1
        current["attempts"].append(key)
        current["inflight"] = dict(version=key, **idea.model_dump())
        event(current, "portfolio", "hypothesis", idea.hypothesis, key)
        event(current, "engineer", "started", "按 20 个起点独立回放常规及双倍成本", key)
    try:
        doc = session.replay(idea.strategy, detail=True)
        ev = session.evaluate(doc["phases"])
        doc.update(protocol="portfolio-rebalance-1", snapshot=session.snapshot_id, engine=session.protocol,
                   version=key, attempt=state["used"]+1, hypothesis=idea.hypothesis, portfolio_evaluation=ev,
                   baseline=session.controls["A6"]["phases"][0]["metrics"], attribution={},
                   limitations=[*ev["limitations"], "账户曲线、逐笔回放和零成本指标仅展示偏移 0"])
        if any(p["metrics"]["unsettled"] > 0 for p in doc["phases"]):
            doc["limitations"].append("部分起点存在期末未结算持仓，须核查零回收收益")
        nodes = [row["node"] for row in state["rounds"]]
        node = _node(doc, nodes, session.controls)
        session.verify()
        artifact = archive(log.folder(name) / key, doc, None, None)
        s = ev["summary"]
        result = (f"第{node['n']}轮 · {node['mode']} · 平均年化 {s['mean_annual']:.2%}，"
                  f"最差回撤 {s['worst_drawdown']:.2%}，回撤合规 {s['within_limit']}/20，"
                  f"双倍成本胜 SPY {s['double_wins']}/20。"
                  + ("达到 A6 改善条件" if ev["improved"] else "通过数值诊断" if ev["passed"]
                     else "、".join(ev["reasons"])))
        with log.edit(name) as current:
            if not current["inflight"] or current["inflight"]["version"] != key:
                raise RuntimeError("调仓研究轮次不一致")
            current["inflight"] = None
            if current["status"] == "cancelled":
                return
            current["rounds"].append(dict(
                version=key, hypothesis=idea.hypothesis, strategy=strategy, artifact=artifact,
                changes=json.dumps(strategy, ensure_ascii=False), node=node, metrics=doc["metrics"],
                baseline=doc["baseline"], reasons=[*ev["reasons"], *doc["limitations"]], qualified=False, rank=[]))
            current["portfolio_rebalance"]["champions"] = champions([*nodes, node])
            current["stale"] = 0 if ev["improved"] else current["stale"]+1
            current["memory"].append(result)
            event(current, "analyst", "result", result, key)
        LOGGER.info("%s %s", name, result)
    except (ValueError, OSError, RuntimeError, ArithmeticError, TypeError, KeyError) as exc:
        log.recover(name, f"调仓回放中断 · {type(exc).__name__}")
        raise


def run(plan: Plan, log: Journal, session: Session, group: str, rounds: int,
        model: Callable = _invoke) -> None:
    if group not in TRACKS or not 1 <= rounds <= 100:
        raise ValueError("组别或轮数超出范围")
    name = f"{plan.id}-{group.lower()}"
    with lock(log.folder(name) / "runner.lock", block=False):
        session.verify()
        prepare(log, name, group, plan, session)
        for _ in range(rounds):
            state = log.raw(name)
            if state["status"] != "active":
                break
            idea = propose(log, state, model)
            if idea is None:
                break
            _submit(log, state, session, idea)
