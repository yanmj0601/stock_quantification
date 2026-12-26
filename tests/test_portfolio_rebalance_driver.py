"""调仓专项只接受受限参数，旧命令无权写入。"""
import pytest

from evoquant.lab.portfolio_rebalance.models import Rule, Plan


def test_only_causal_execution_settings_are_open():
    assert Rule().max_positions == 12
    assert Rule(mode="event", trend_days=20, review=5).defense == "standard"
    assert Rule(mode="hybrid", batches=4, review=2, defense="blended").batches == 4
    assert Rule(mode="staggered", batches=3, rebalance=15).retain == 4
    for kwargs in [dict(overlay=True), dict(formula="open"), dict(rebalance=2),
                   dict(batches=2), dict(mode="event", review=5, rebalance=5),
                   dict(mode="staggered", rebalance=15, batches=2), dict(trend_days=20),
                   dict(mode="hybrid", batches=1), dict(defense="off"), dict(allocation="equal")]:
        with pytest.raises(ValueError):
            Rule(**kwargs)
    with pytest.raises(ValueError):
        Plan(id="bad/path", objective="测试", budget=1)


def sample():
    import numpy as np
    import pandas as pd
    from evoquant.lab.data import Panel

    index = pd.bdate_range('2022-01-01', periods=102).strftime('%Y-%m-%d')
    close = pd.DataFrame(100. + np.random.default_rng(2).normal(size=(102, 20)).cumsum(0),
                         index=index, columns=[str(i) for i in range(20)])
    return Panel(close.copy(), close + 1, close - 1, close, close*100_000,
                 close['0'], close['1'], close['2'] / 5)


def test_phase_feedback_resume_limits_and_history_isolation(tmp_path):
    import json
    from evoquant.lab.artifacts import read_round
    from evoquant.lab.control import Journal
    from evoquant.lab.portfolio_rebalance.driver import Session, run

    log = Journal(tmp_path)
    plan = Plan(id="test", objective="比较调仓", budget=2)
    s = Session(sample(), "fixture")
    messages = []

    def model(prompt, context):
        msg = json.loads(context)
        assert len(msg["training"]) == msg["round"] - 1
        assert "外组引导" not in context
        if msg["round"] == 2:
            assert "within_limit" in msg["training"][0]["summary"]
        messages.append(msg["round"])
        return json.dumps({"hypothesis": "观察换手", "strategy": dict(
            mode="event", review=2, retain=msg["round"], trend_days=20)})

    run(plan, log, s, "C", 1, lambda *_: '{"hypothesis":"外组引导","strategy":{"mode":"hybrid","batches":2}}')
    run(plan, log, s, "B", 1, model)
    run(plan, log, s, "B", 2, model)
    run(plan, log, s, "B", 1, model)
    assert messages == [1, 2]
    state = log.raw("test-b")
    assert not state["selected"] and state["status"] == "no_candidate"
    assert state["used"] == len(state["rounds"]) == 2
    v = state["rounds"][0]["version"]
    doc = read_round(log, "test-b", v)
    assert [p["offset"] for p in doc["phases"]] == list(range(20))
    assert not doc["eligible"] and doc["research_only"] and doc["metrics"] == doc["phases"][0]["metrics"]
    assert doc["stress"]["double"]["annual"] == doc["phases"][0]["annual_double"]
    assert doc["curve"] and doc["snapshots"]
    with pytest.raises(ValueError, match="协议|计划"):
        run(plan.model_copy(update={"budget": 3}), log, s, "B", 1, model)
    (log.folder("test-b") / v / "report.gz").write_bytes(b"changed")
    with pytest.raises(RuntimeError, match="报告"):
        run(plan, log, s, "B", 1, model)


def test_stale_guidance_drops_proposal_and_duplicate_not_charged(tmp_path):
    from evoquant.lab.control import Journal
    from evoquant.lab.portfolio_rebalance.driver import Session, run

    log = Journal(tmp_path)
    plan = Plan(id="test", objective="比较调仓", budget=2)
    session = Session(sample(), "fixture")
    reply = '{"hypothesis":"分两批","strategy":{"mode":"staggered","batches":2}}'

    def guide(*_):
        log.control("test-a", "guide", "优先风险", "人")
        return reply

    run(plan, log, session, "A", 1, guide)
    assert log.raw("test-a")["used"] == 0
    run(plan, log, session, "A", 1, lambda *_: reply)
    with pytest.raises(RuntimeError, match="预检"):
        run(plan, log, session, "A", 1, lambda *_: reply)
    assert log.raw("test-a")["used"] == 1


def test_generic_runner_rejects_rebalance_studies(tmp_path, monkeypatch):
    from argparse import Namespace
    from evoquant.lab.control import Journal, Ticket
    from tools import run_research_study

    monkeypatch.setenv("EVOQUANT_LAB_ROOT", str(tmp_path))
    log = Journal()
    log.create(Ticket(id="rotation", title="调仓", track="portfolio", objective="测试", budget=1), "test")
    with log.edit("rotation") as state:
        state["portfolio_rebalance"] = {"group": "C"}
        state["inflight"] = {"version": "abc"}
    before = log.raw("rotation")
    with pytest.raises(ValueError, match="run_portfolio_rebalance"):
        run_research_study.run(Namespace(action="auto", id="rotation", plan=None))
    assert log.raw("rotation") == before


def test_rebalance_web_replay_and_unavailable_promotion(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from evoquant.lab.control import Journal
    from evoquant.lab.portfolio_rebalance.driver import Session, run
    from evoquant.lab.tracking import track
    from evoquant.routes.studies import register_routes

    monkeypatch.setenv("EVOQUANT_LAB_ROOT", str(tmp_path))
    log = Journal()
    app = FastAPI()
    register_routes(app)
    plan = Plan(id="offline", objective="只用固定池训练", budget=1)
    reply = '{"hypothesis":"分批加均线保护","strategy":{"mode":"hybrid","batches":2,"trend_days":10}}'
    run(plan, log, Session(sample(), "fixture"), "C", 1, lambda *_: reply)
    name = "offline-c"
    with TestClient(app) as client:
        detail = client.get(f"/api/studies/{name}").json()
        row = detail["rounds"][0]
        report = client.get(f"/api/studies/{name}/rounds/{row['version']}").json()
        assert detail["status"] == "no_candidate" and not detail["selected"]
        assert report["portfolio_evaluation"] == row["node"]["evaluation"]
        assert report["strategy"]["trend_days"] == 10
        assert report["metrics"] == report["phases"][0]["metrics"]
        controls = detail["portfolio_rebalance"]["controls"]
        assert report["baseline"] == controls["A6"]["phases"][0]["metrics"]
        assert set(controls) == {"A5", "A6"}
        assert not row["qualified"] and not report["eligible"]
    with pytest.raises(RuntimeError, match="锁定"):
        track(log, name)
