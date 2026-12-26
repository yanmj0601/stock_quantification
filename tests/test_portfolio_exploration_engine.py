"""固定样例核验组合探索的账户、调仓、退出及因果边界。"""
from dataclasses import replace
import json

import numpy as np
import pandas as pd
import pytest

from evoquant.lab.data import Panel
from evoquant.lab.formula import calculate
from evoquant.lab.portfolio import run
from evoquant.lab.portfolio_exploration.engine import simulate
from evoquant.lab.portfolio_exploration.models import Strategy


def sample() -> Panel:
    dates = pd.bdate_range("2024-01-02", periods=83).strftime("%Y-%m-%d")
    prices = pd.DataFrame(100. + np.arange(len(dates))[:, None] * np.arange(1, 13) / 20,
                          index=dates, columns=list("ABCDEFGHIJKL"))
    return Panel(prices.copy(), prices + 1, prices - 1, prices, prices * 100_000,
                 prices.A.copy(), prices.B.copy(), prices.A * .15)


def strategy(**overrides) -> Strategy:
    return Strategy(**dict(dict(formula="close", max_positions=8, rebalance=10,
                                market="standard", defense="standard", allocation="equal",
                                overlay=False, retain=0, exit_formula=None), **overrides))


@pytest.mark.parametrize("overlay", [False, True])
def test_standard_and_matched_controls(overlay):
    panel = sample()
    signals = (panel.close < 133).astype(float) if overlay else None
    cfg = dict(max_positions=8, rebalance=10)
    original = run(panel, cfg, signals, scores=calculate(panel, "close"))
    actual = simulate(panel, strategy(overlay=overlay), signals)
    assert actual["group"] == original["group"]
    assert actual["groups"] == original["groups"]
    assert actual["fills"] == original["fills"]
    assert actual["matched_annual"] == pytest.approx(run(panel, cfg)["metrics"]["annual"])
    assert actual["folds"] == original["folds"]
    assert actual["stress"] == original["stress"]
    assert not actual["eligible"] and actual["sector_mode"] == "fixed"
    json.dumps(actual, allow_nan=False)


def test_exit_overrides_new_entry_and_preserves_other_shares_across_gap():
    p = sample()
    p.high.iloc[60, -1] = 1000
    p.high.iloc[62, -2] = 1000
    p.open.iloc[63, -3] *= 2
    r = simulate(p, strategy(exit_formula="high > 500"))
    assert "L" not in r["plans"][0]["weights"]
    trades = [f for f in r["fills"] if f["session"] == p.close.index[63]]
    assert [(f["symbol"], f["side"]) for f in trades] == [("K", "sell")]
    assert trades[0]["signal_date"] == p.close.index[62]
    p.open.iloc[63, -2] = p.close.iloc[63, -2] = np.nan
    frozen = simulate(p, strategy(exit_formula="high > 500"))
    assert frozen["cancellations"][0]["symbol"] == "K"
    assert any(h["symbol"] == "K" and h["frozen"] for h in frozen["snapshots"][2]["holdings"])
    assert all(f["session"] != p.close.index[64] for f in frozen["fills"])


def test_trigger_on_rebalance_is_sell_only_despite_increasing_market_budget():
    p = sample()
    p.vix.iloc[60] = 33.
    p.close.iloc[70:, 4:] *= .5
    p.open.iloc[71:, 4:] *= .5
    r = simulate(p, strategy())
    prev = r["curve"][9]["exposure"]
    assert 0 < prev < .4
    plan = next(t for t in r["plans"] if t["session"] == p.close.index[70])
    assert sum(plan["weights"].values()) <= prev * .5 + 1e-9
    assert not any(f["side"] == "buy" and f["signal_date"] == plan["session"] for f in r["fills"])


def test_staged_defense_deleverages_then_restores_on_rebalance():
    p = sample()
    p.close.iloc[62:68] *= .88
    p.open.iloc[63:69] *= .88
    r = simulate(p, strategy(defense="staged", market="off"))
    assert r["plans"][1]["session"] == p.close.index[62]
    assert sum(r["plans"][1]["weights"].values()) == pytest.approx(.75, abs=.001)
    assert sum(r["plans"][2]["weights"].values()) == pytest.approx(1.)
    assert r["plans"][2]["session"] == p.close.index[70]


def test_open_execution_is_independent_of_close_and_daily_volume():
    p = sample()
    before = simulate(p, strategy())
    p.close.iloc[61, -1] = np.nan
    p.volume.iloc[61, -2] = 0
    after = simulate(p, strategy())
    assert [f for f in before["fills"] if f["session"] == p.open.index[61]] == [
        f for f in after["fills"] if f["session"] == p.open.index[61]]


def test_random_rank_repeats_and_matched_is_invariant():
    p = sample()
    rule = strategy(allocation="rank", retain=2, market="gradual")
    a, b, c = [simulate(p, rule, random_seed=seed) for seed in [1, 1, 2]]
    assert a["fills"] == b["fills"] and a["fills"] != c["fills"]
    assert a["matched_annual"] == c["matched_annual"]
    weights = a["plans"][0]["weights"]
    assert max(weights.values()) <= .15
    assert sum(weights.values()) == pytest.approx(1)
    assert len(set(weights.values())) > 1
    p.close.iloc[41:60:2, -1] *= .8
    weights = simulate(p, strategy(allocation="inverse_vol"))["plans"][0]["weights"]
    assert weights["L"] < weights["K"]


def test_reject_ambiguous_setup():
    p = sample()
    with pytest.raises(ValueError, match="固定"):
        simulate(replace(p, members=p.close > 0), strategy())
    with pytest.raises(ValueError, match="择时"):
        simulate(p, strategy(overlay=True))
    with pytest.raises(ValueError, match="退出"):
        simulate(p, strategy(exit_formula="close"))


def test_offset_shifts_only_rebalances_and_keeps_calendar():
    p = sample()
    rule = strategy()
    base = simulate(p, rule)
    shifted = simulate(p, rule, offset=4)
    assert shifted["offset"] == 4
    assert shifted["groups"]["SPY"] == base["groups"]["SPY"]
    assert [c["session"] for c in shifted["curve"]] == [c["session"] for c in base["curve"]]
    assert shifted["plans"][0]["session"] == p.close.index[64]
    assert shifted["fills"][0]["session"] == p.close.index[65]
    assert shifted["plans"][1]["session"] == p.close.index[74]
    for value in [-1, 10, 1.2, True]:
        with pytest.raises(ValueError, match="偏移"):
            simulate(p, rule, offset=value)


def test_retention_affects_selection_but_not_rank_weight():
    p = sample()
    p.close.iloc[70, :2] = [200., 195.]
    p.close.iloc[70, -1] = 110.
    r = simulate(p, strategy(allocation="rank", retain=1, market="off"))
    weights = r["plans"][1]["weights"]
    # A、B 首次升到一二名，旧仓 E 仍在第九名缓冲区，应保留但只拿最低权重。
    assert "B" not in weights and "E" in weights
    assert weights["A"] == max(weights.values())
    assert weights["E"] == min(weights.values())


def test_fee_cash_reconstruction_and_frozen_terminal_holdings():
    p = sample()
    p.open.iloc[-1, -1] = p.close.iloc[-1, -1] = np.nan
    r = simulate(p, strategy())
    cash = r["config"]["initial_cash"]
    shares = dict.fromkeys(p.close.columns, 0.)
    for trade in r["fills"]:
        direction = 1 if trade["side"] == "buy" else -1
        cash -= trade["shares"] * trade["price"] * direction + trade["fee"] + trade["slippage"]
        shares[trade["symbol"]] += direction * trade["shares"]
        assert cash >= -1e-7
        assert shares[trade["symbol"]] >= -1e-7
    assert r["metrics"]["unsettled"] == pytest.approx(shares["L"] * p.close.L.iloc[-2])
    assert r["metrics"]["unsettled"] > 0
    assert r["curve"][-1]["equity"] == pytest.approx(cash + r["metrics"]["unsettled"])
    assert r["metrics"]["zero_recovery_return"] == pytest.approx(cash/100000 - 1)


def test_gradual_market_and_overlay_with_missing_signal():
    p = sample()
    p.vix.iloc[60] = 30.
    signals = p.close * 0. + 1.
    signals.iloc[60, -1] = np.nan
    rule = strategy(overlay=True, market="gradual")
    r = simulate(p, rule, signals)
    assert r["plans"][0]["budget"] == pytest.approx(.5)
    assert sum(r["plans"][0]["weights"].values()) == pytest.approx(.5 * 7 / 8)
    assert "L" not in r["plans"][0]["weights"]
    p.open.iloc[69:] *= .5
    p.close.iloc[69:] *= .5
    changed = simulate(p, rule, signals)
    assert changed["curve"][:8] == r["curve"][:8]
    assert changed["plans"][0] == r["plans"][0]
