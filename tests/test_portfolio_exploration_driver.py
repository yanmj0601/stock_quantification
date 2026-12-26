"""组合专项的输入、权限及预算边界。"""
import pytest

from evoquant.lab.portfolio_exploration.models import Experiment, Strategy


def test_accept_rank_and_bounded_choices():
    strategy = Strategy(formula="close")
    assert strategy.rebalance == 10 and strategy.retain == 0 and not strategy.overlay
    for kw in (dict(max_positions=16), dict(retain=-1), dict(rebalance=0), dict(overlay=1),
               dict(defense="never"), dict(script="run"), dict(fee_rate=0)):
        with pytest.raises(ValueError):
            Strategy(formula="close", **kw)


def test_batch_cannot_escape_or_spend_more_than_requested():
    plan = dict(id="example", objective="比较调仓", budget=5, seed={"formula": "close"})
    assert Experiment(**plan).seed.max_positions == 12
    for kw in (dict(id="../other"), dict(budget=101), dict(budget=0), dict(track="timing")):
        with pytest.raises(ValueError):
            Experiment(**(plan | kw))


def market():
    import numpy as np
    import pandas as pd
    from evoquant.lab.data import Panel
    days = pd.bdate_range("2020-01-01", periods=99).strftime("%Y-%m-%d")
    close = pd.DataFrame(100 + np.random.default_rng(7).normal(size=(99, 20)).cumsum(axis=0),
                         index=days, columns=[str(i) for i in range(20)])
    return Panel(close, close + 2, close - 2, close, close * 100_000,
                 close["0"], close["1"], close["2"] / 5)


def test_diagnostic_completes_despite_ineligibility_and_restart(tmp_path):
    import json
    from evoquant.lab.portfolio_exploration.driver import Session, run
    from evoquant.lab.control import Journal
    from evoquant.lab.artifacts import read_round
    log = Journal(tmp_path)
    session = Session(market(), "sample")
    plan = Experiment(id="pm", objective="稳定选股", budget=5, seed=Strategy(formula="close"))
    requests = []

    def propose(prompt, context):
        msg = json.loads(context)
        assert "other" not in context
        requests.append(msg["round"])
        return json.dumps(dict(hypothesis="改变回看窗口", strategy=dict(
            formula=f"close / lag(close, {msg['round']})")))

    run(plan, log, session, 2, "A", propose)
    assert log.raw("pm-a")["used"] == 2
    run(plan, log, session, 5, "A", propose)
    run(plan, log, session, 5, "A", propose)
    assert requests == [1, 2, 3, 4, 5]
    state = log.raw("pm-a")
    assert state["used"] == 5 and len(state["rounds"]) == 5
    assert state["status"] == "no_candidate" and state["selected"] is None
    assert all(not r["qualified"] for r in state["rounds"])
    doc = read_round(log, "pm-a", state["rounds"][-1]["version"])
    assert doc["research_only"] and not doc["eligible"]
    with pytest.raises(ValueError, match="计划|协议"):
        run(plan.model_copy(update={"budget": 8}), log, session, 2, "A", propose)
    row = state["rounds"][0]
    (log.folder("pm-a") / row["version"] / "report.gz").write_bytes(b"changed")
    with pytest.raises((ValueError, RuntimeError), match="报告|校验"):
        run(plan, log, session, 1, "A", propose)


def test_stale_proposals_and_duplicate_strategies_do_not_spend(tmp_path):
    from evoquant.lab.portfolio_exploration.driver import Session, run
    from evoquant.lab.control import Journal
    log = Journal(tmp_path)
    session = Session(market(), "sample")
    plan = Experiment(id="pm", objective="组合", budget=2, seed=Strategy(formula="close"))

    def pause(prompt, context):
        log.control("pm-b", "pause", "等待", "人工")
        return '{"hypothesis":"测试","strategy":{"formula":"volume"}}'

    run(plan, log, session, 1, "B", pause)
    assert log.raw("pm-b")["used"] == 0 and log.raw("pm-b")["status"] == "paused"
    log.control("pm-b", "resume", "继续", "人工")
    with pytest.raises(RuntimeError):
        run(plan, log, session, 1, "B",
            lambda *_: '{"hypothesis":"重复","strategy":{"formula":"(close)"}}')
    assert log.raw("pm-b")["used"] == 0


def test_overlay_never_fills_cancelled_entry_after_halt(tmp_path, monkeypatch):
    from evoquant.lab.portfolio_exploration import driver

    p = market()
    p.close.iloc[10, 0] = float('nan')
    ref = p.close * float('nan')
    ref.iloc[9, 0] = 1.
    monkeypatch.setattr(driver, 'snapshot', lambda root: 'sample')
    monkeypatch.setattr(driver, 'reference', lambda panel, root: ref)
    targets = driver.Session(p, 'sample', tmp_path).signals
    assert targets.iloc[9, 0] == 1.
    assert targets.iloc[10:11, 0].isna().all()
    assert targets.iloc[11, 0] == 0.
