"""临时目录内贯通三组离线提案、资金回放、断点恢复和原工作台只读接口。"""
from argparse import Namespace
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
import numpy as np
import pandas as pd
import pytest

from evoquant.lab.artifacts import read_round
from evoquant.lab.control import Journal
from evoquant.lab.data import Panel
from evoquant.lab.portfolio_exploration.driver import Session, run
from evoquant.lab.portfolio_exploration.models import Experiment, Strategy
from evoquant.lab.tracking import track
from evoquant.routes.studies import register_routes
from tools import run_research_study


@pytest.fixture
def study(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("EVOQUANT_LAB_ROOT", str(tmp_path / "lab"))
    days = pd.bdate_range("2023-05-02", periods=95).strftime("%Y-%m-%d")
    step = np.arange(len(days))[:, None]
    slopes = np.arange(1, 17)[None, :]
    close = pd.DataFrame(100 + .01 * step * slopes + np.sin(step / slopes), index=days,
                         columns=[f"S{i:02}" for i in range(16)])
    panel = Panel(close - .2, close + 1, close - 1, close, close * 80_000,
                  close.S05, close.S12, close.S00 * .16)
    plan = Experiment(id="offline", objective="比较组合排序", budget=3, seed=Strategy(formula="close"))
    return plan, Journal(), panel


def _response(group: str, n: int) -> str:
    window = 3 * "ABC".index(group) + n
    return json.dumps({"hypothesis": f"只在组内使用-{group}-{n}",
                       "strategy": {"formula": f"close / lag(close, {window})"}})


def test_three_group_resume_isolation_and_read_compatibility(study):
    plan, log, panel = study
    first = {}
    for group in "ABC":
        name = f"offline-{group.lower()}"
        run(plan, log, Session(panel, "fixed"), 1, group,
            lambda prompt, context, g=group: _response(g, 1))
        first[group] = log.raw(name)["rounds"][0]
        log.control(name, "guide", f"方向-{group}", "试验员")

    def offline_model(prompt, context):
        request = json.loads(context)
        n = request["round"]
        assert n in (2, 3)
        assert len(request["guidance"]) == 1
        group = request["guidance"][0][-1]
        assert group in "ABC"
        assert [r["hypothesis"] for r in request["training"][1:]] == [
            f"只在组内使用-{group}-{k}" for k in range(1, n)]
        for other in set("ABC") - {group}:
            assert f"只在组内使用-{other}" not in context and f"方向-{other}" not in context
        return _response(group, n)

    # 重建会话和日志，先单独推进 B 组，再让三组从各自剩余预算接续。
    run(plan, Journal(), Session(panel, "fixed"), 1, "B", offline_model)
    assert {s["id"]: s["used"] for s in log.list()} == {"offline-a": 1, "offline-b": 2, "offline-c": 1}
    run(plan, Journal(), Session(panel, "fixed"), 3, "ABC", offline_model)
    run(plan, Journal(), Session(panel, "fixed"), 1, "ABC",
        lambda *_: pytest.fail("已结束课题不得再次请求模型"))

    app = FastAPI()
    register_routes(app)
    with TestClient(app) as client:
        for group in "ABC":
            name = f"offline-{group.lower()}"
            state = log.raw(name)
            assert state["rounds"][0] == first[group]
            assert state["used"] == len(state["rounds"]) == len(state["memory"]) == 3
            assert [row["hypothesis"] for row in state["rounds"]] == [
                f"只在组内使用-{group}-{n}" for n in (1, 2, 3)]
            assert state["status"] == "no_candidate" and state["selected"] is None
            assert all(not row["qualified"] for row in state["rounds"])
            with pytest.raises(RuntimeError, match="锁定"):
                track(log, name)
            version = state["rounds"][-1]["version"]
            report = read_round(log, name, version)
            assert report["research_only"] and not report["eligible"]
            assert report["fills"] and report["plans"] and report["snapshots"]
            assert report["metrics"] == state["rounds"][-1]["metrics"]
            response = client.get(f"/api/studies/{name}/rounds/{version}")
            assert response.status_code == 200
            assert response.json() == report


def test_legacy_runner_cannot_inject_a_strategy(study, tmp_path):
    plan, log, panel = study
    run(plan, log, Session(panel, "fixed"), 1, "A", lambda *_: _response("A", 1))
    before = log.raw("offline-a")
    assert before["status"] == "active"
    path = tmp_path / "proposal.json"
    path.write_text(json.dumps({"proposals": [{"hypothesis": "外部提案", "formula": "open"}]}))
    for action in ("run", "auto"):
        args = Namespace(action=action, id="offline-a", plan=path if action == "run" else None,
                         root=tmp_path, history=None, rounds=1)
        with pytest.raises(ValueError, match="run_portfolio_exploration"):
            run_research_study.run(args)
        assert log.raw("offline-a") == before
