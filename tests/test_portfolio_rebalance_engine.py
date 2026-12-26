"""以可手算的合成截面检验分批、事件和二十个独立起点。"""
import json

import numpy as np
import pandas as pd
import pytest

from evoquant.lab.data import Panel
from evoquant.lab.portfolio_exploration.engine import simulate
from evoquant.lab.portfolio_exploration.models import Strategy
from evoquant.lab.portfolio_rebalance.engine import Book
from evoquant.lab.portfolio_rebalance.models import Rule


def sample() -> Panel:
    days = pd.bdate_range("2023-03-01", periods=111).strftime("%Y-%m-%d")
    close = pd.DataFrame(100 + np.arange(len(days))[:, None] * np.arange(1, 17) / 20,
                         index=days, columns=list("ABCDEFGHIJKLMNOP"))
    return Panel(close.copy(), close + 1, close - 1, close, close * 100_000,
                 close.A.copy(), close.B.copy(), close.A * .15)


def rule(**kwargs) -> Rule:
    return Rule(**(dict(mode="periodic", rebalance=20, batches=1, review=1, retain=4,
                        trend_days=0, defense="standard", market="standard", max_positions=12,
                        allocation="rank") | kwargs))


@pytest.mark.parametrize("defense", ["standard", "staged"])
def test_whole_book_matches_original_and_both_costs(defense):
    p = sample()
    p.close.iloc[72:82] *= .81
    p.open.iloc[73:83] *= .81
    b = Book(p)
    r = rule(defense=defense)
    legacy = Strategy(formula=r.formula, allocation="rank", max_positions=12, retain=4,
                      rebalance=20, defense=defense)
    original = simulate(p, legacy, offset=4)
    report = b.replay(r, 4, trace=True)
    assert report["metrics"] == original["metrics"]
    assert report["folds"] == original["folds"]
    assert report["fills"] == original["fills"]
    assert b.replay(r, 4)["metrics"] == report["metrics"]
    assert b.replay(r, 4, cost_scale=2.)["metrics"] == original["stress"]["double"]
    assert b.benchmarks["SPY"] == report["groups"]["SPY"] == original["groups"]["SPY"]
    assert report["groups"]["QQQ"] == original["groups"]["QQQ"]
    json.dumps(report, allow_nan=False)


def test_independent_offsets_hold_same_benchmark_calendar_even_for_short_cycles():
    b = Book(sample())
    r = rule(rebalance=5)
    initial = b.replay(r, 19, trace=True)
    reports = [b.replay(r, i, trace=True) for i in range(20)]
    assert reports[19] == initial
    for i, report in enumerate(reports):
        assert report["plans"][0]["session"] == b.data.days[60+i]
        assert report["fills"][0]["session"] == b.data.days[61+i]
        assert report["curve"][0]["session"] == b.data.days[61]
        assert report["curve"][-1]["session"] == b.data.days[-1]
    for bad in [-1, 20, True, 1.5]:
        with pytest.raises(ValueError, match="偏移"):
            b.replay(r, bad)


def test_staggered_does_not_rebalance_protected_shares_on_open_gap():
    p = sample()
    p.open.iloc[71, -1] *= 1.2
    r = rule(mode="staggered", batches=2)
    report = Book(p).replay(r, 0, trace=True)
    positions = report["snapshots"]
    first = {h["symbol"]: h["shares"] for h in positions[0]["holdings"]}
    second = {h["symbol"]: h["shares"] for h in positions[10]["holdings"]}
    assert len(first) == 6 and len(second) == 12
    assert {k: second[k] for k in first} == first
    assert not any(t["session"] == p.close.index[71] and t["symbol"] in first for t in report["fills"])
    assert all(len(s["holdings"]) <= 12 and s["cash"] >= 0 for s in positions)
    assert sum(report["plans"][0]["weights"].values()) == pytest.approx(.5)


@pytest.mark.parametrize("mode,batches", [("event", 1), ("hybrid", 2)])
def test_event_replaces_only_outside_buffer_unless_trend_valid(mode, batches):
    p = sample()
    p.close.iloc[58, -1] *= .5
    b = Book(p)
    r = rule(mode=mode, retain=0, batches=batches)
    report = b.replay(r, 0, trace=True)
    fills = [f for f in report["fills"] if f["session"] == p.close.index[64]]
    assert [f["side"] for f in fills] == ["sell", "buy"]
    assert fills[0]["symbol"] == "P" and fills[0]["signal_date"] == p.close.index[63]
    protected = b.replay(rule(mode=mode, batches=batches, retain=0, trend_days=10), 0, trace=True)
    assert not any(f["session"] == p.close.index[64] for f in protected["fills"])
    assert report["metrics"] == b.replay(r, 0)["metrics"]


def test_frozen_event_exit_does_not_create_duplicate_slot_or_reissue_order():
    p = sample()
    p.close.iloc[58, -1] *= .5
    p.open.iloc[64, -1] = p.close.iloc[64, -1] = np.nan
    p.open.iloc[65, -1] *= .7
    r = rule(mode="hybrid", batches=2, retain=0)
    report = Book(p).replay(r, 0, trace=True)
    assert any(c["symbol"] == "P" for c in report["cancellations"])
    assert not any(f["session"] in p.close.index[64:66] for f in report["fills"])
    assert len(report["snapshots"][3]["holdings"]) == 6
    assert report["metrics"]["frozen_days"] == 1
    assert all(len(s["holdings"]) == len({h["symbol"] for h in s["holdings"]}) <= 12
               for s in report["snapshots"])


def test_blended_defense_and_future_data_isolation():
    p = sample()
    p.close.iloc[62:] *= .88
    p.open.iloc[63:] *= .88
    r = rule(defense="blended")
    report = Book(p).replay(r, 0, trace=True)
    assert report["plans"][1]["defense_scale"] == pytest.approx(.875)
    p.close.iloc[72:] *= .5
    p.open.iloc[72:] *= .5
    other = Book(p).replay(r, 0, trace=True)
    assert other["curve"][:11] == report["curve"][:11]
    assert other["plans"][:2] == report["plans"][:2]


@pytest.mark.parametrize("mode,batches", [("periodic", 1), ("event", 1), ("staggered", 3), ("hybrid", 3)])
def test_reconcile_slots_costs_and_trace_under_gaps(mode, batches):
    p = sample()
    prices = np.random.default_rng(7).normal(.001, .03, p.close.shape).cumsum(axis=0)
    p.close.iloc[:, :] = np.exp(prices) * 100.
    p.open.iloc[1:, :] = p.close.to_numpy()[:-1]
    p.close.iloc[71:74, 4:10] = p.open.iloc[71:74, 4:10] = np.nan
    p.close.iloc[-1, :] = p.open.iloc[-1, :] = np.nan
    p.vix.iloc[77:85] = 31.
    b = Book(p)
    r = rule(mode=mode, batches=batches, rebalance=15, retain=0, defense="blended")
    detailed = b.replay(r, 0, cost_scale=2., trace=True)
    assert detailed["metrics"] == b.replay(r, 0, cost_scale=2.)["metrics"]
    cash = detailed["config"]["initial_cash"]
    shares = dict.fromkeys(p.close.columns, 0.)
    for trade in detailed["fills"]:
        direction = 1 if trade["side"] == "buy" else -1
        gross = trade["shares"] * trade["price"]
        cash -= direction * gross + trade["fee"] + trade["slippage"]
        shares[trade["symbol"]] += direction * trade["shares"]
        assert cash >= -1e-7 and min(shares.values()) >= -1e-7
        assert trade["fee"] + trade["slippage"] == pytest.approx(.003 * gross)
    assert detailed["curve"][-1]["cash"] == pytest.approx(cash, abs=1e-7)
    assert detailed["curve"][-1]["equity"] == pytest.approx(cash + detailed["metrics"]["unsettled"])
    assert all(len(s["holdings"]) <= 12 for s in detailed["snapshots"])


@pytest.mark.parametrize("scale", [1., 2.])
def test_event_purchase_cannot_spend_later_batch_cash_after_overnight_drop(scale):
    p = sample()
    p.close.iloc[58, -1] *= .5
    p.open.iloc[64, -1] *= .4
    r = rule(mode="hybrid", batches=2, retain=0)
    report = Book(p).replay(r, 0, cost_scale=scale, trace=True)
    sale, buy = [f for f in report["fills"] if f["session"] == p.close.index[64]]
    assert (sale["side"], buy["side"]) == ("sell", "buy")
    proceeds = sale["price"] * sale["shares"] - sale["fee"] - sale["slippage"]
    outlay = buy["price"] * buy["shares"] + buy["fee"] + buy["slippage"]
    assert outlay == pytest.approx(proceeds)
    assert report["snapshots"][3]["cash"] == pytest.approx(report["snapshots"][2]["cash"])


def test_simultaneous_events_in_two_batches_have_separate_spending_limits():
    p = sample()
    p.close.loc[p.close.index[68], ["P", "J"]] *= .5
    p.open.loc[p.open.index[74], "P"] *= .4
    p.open.loc[p.open.index[74], "J"] *= 1.8
    report = Book(p).replay(rule(mode="hybrid", batches=2, retain=0), 0, trace=True)
    trades = {f["symbol"]: f for f in report["fills"] if f["session"] == p.close.index[74]}
    assert set(trades) == {"P", "J", "D", "C"}
    for old, new in (("P", "D"), ("J", "C")):
        sale, buy = trades[old], trades[new]
        proceeds = sale["price"] * sale["shares"] - sale["fee"] - sale["slippage"]
        outlay = buy["price"] * buy["shares"] + buy["fee"] + buy["slippage"]
        assert 0 < outlay <= proceeds + 1e-8


def test_staggered_exhausted_budget_does_not_leave_phantom_slots():
    # 其余批次恰好耗尽风险预算时，浮点残差不能使应清仓的股票保留名额。
    days = pd.bdate_range("2024-01-01", periods=100).strftime("%Y-%m-%d")
    prices = pd.DataFrame(100 + np.random.default_rng(7).normal(size=(100, 20)).cumsum(0),
                          index=days, columns=[str(i) for i in range(20)])
    panel = Panel(prices, prices+2, prices-2, prices, prices*100_000,
                  prices["0"], prices["1"], prices["2"]/5)
    report = Book(panel).replay(rule(mode="staggered", batches=2), 5, cost_scale=2., trace=True)
    cleared = next(s for s in report["snapshots"] if s["session"] == "2024-04-30")
    assert len(cleared["holdings"]) == 6
    assert cleared["cash"] > 0
