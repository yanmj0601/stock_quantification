"""小样本验收资金、行业、择时和只看过去约束。"""
from __future__ import annotations

import json
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from evoquant.lab.portfolio import run

RULES = dict(lookback=4, short=2, max_positions=2, rebalance=3, position_cap=.5,
             sector_cap=1., min_sector_size=2, min_turnover=0., dynamic=False)


def sample(sectors=False):
    dates = pd.bdate_range("2025-01-01", periods=17).strftime("%Y-%m-%d")
    close = pd.DataFrame(100. + np.arange(17)[:, None] * np.arange(4, 0, -1)[None, :],
                         index=dates, columns=list("ABCD"))
    return SimpleNamespace(
        open=close - .5, close=close, volume=close * 100_000,
        spy=close.D, qqq=close.C, vix=close.D * 0.15,
        sectors=pd.DataFrame([["a", "a", "b", "b"]] * 17, index=dates,
                             columns=close.columns) if sectors else None,
        members=close > 0 if sectors else None)


def test_fixed_universe_timing_and_benchmarks():
    p = sample()
    full = run(p, RULES)
    assert set(full["groups"]) == {"SPY", "QQQ", "B", "C", "G0", "G"}
    assert not full["eligible"] and full["sector_mode"] == "fixed"
    assert "固定" in "".join(full["limitations"])
    assert full["fills"][0]["session"] == p.close.index[5]
    assert full["fills"][0]["signal_date"] == p.close.index[4]
    assert full["plans"][0]["weights"] == {"A": .5, "B": .5}
    assert full["plans"][-1]["session"] == p.close.index[-1]
    assert full["metrics"]["net_return"] == pytest.approx(full["curve"][-1]["equity"] / 100000 - 1)
    assert full["groups"]["SPY"]["net_return"] == pytest.approx(p.spy.iloc[-1] / p.spy.iloc[4] - 1)
    assert full["metrics"]["excess"] == full["metrics"]["annual"] - full["groups"]["SPY"]["annual"]
    assert full["metrics"]["cost"] == pytest.approx(sum(f["fee"] + f["slippage"] for f in full["fills"]) / 100000)
    assert full["metrics"]["max_drawdown"] >= 0
    assert len(full["folds"]) == 3
    assert np.prod([1 + f["net_return"] for f in full["folds"]]) == pytest.approx(1 + full["metrics"]["net_return"])
    assert not any(f["session"] == p.close.index[6] for f in full["fills"])
    assert full["fills"][-1]["forced"]
    assert full["holdings"] == full["snapshots"][-1]["holdings"]
    assert full["curve"][-1]["cash"] == full["curve"][-1]["equity"]
    json.dumps(full, allow_nan=False)
    timing = p.close * 0.
    joint = run(p, RULES, timing)
    assert joint["group"] == "H"
    assert joint["groups"]["G"] == full["metrics"]
    assert joint["metrics"]["exposure"] == 0.
    assert joint["attribution"]["H-G"] < 0
    assert not joint["fills"]


def test_historical_selection_and_causal_scores():
    panel = sample(True)
    cfg = {**RULES, "sector_fraction": .5, "sector_mode": "required", "max_positions": 1}
    baseline = run(panel, cfg)
    assert set("ABCDEFG").issubset({"A", *baseline["groups"]})
    assert list(baseline["plans"][0]["weights"]) == ["A"]
    assert baseline["plans"][0]["industries"] == ["a"]
    scores = -panel.close
    custom = run(panel, cfg, scores=scores)
    assert list(custom["plans"][0]["weights"]) == ["B"]
    assert custom["groups"]["E"] == baseline["groups"]["E"]
    assert "G-E-F+D" in custom["attribution"]
    panel.sectors.iloc[9:] = "b"
    panel.close.iloc[9:] *= 1.25
    panel.open.iloc[9:] *= 1.25
    assert run(panel, cfg)["plans"][:2] == baseline["plans"][:2]
    assert run(panel, cfg)["curve"][:4] == baseline["curve"][:4]
    assert not run(panel, cfg)["eligible"]
    assert run(panel, cfg)["plans"][2]["budget"] == 0


def test_gaps_cancel_orders_reset_selection_and_settlement():
    p = sample()
    p.open.iloc[5, 0] = np.nan
    p.close.iloc[5, 0] = np.nan
    report = run(p, RULES)
    assert report["cancellations"][0]["symbol"] == "A"
    assert "A" not in report["plans"][1]["weights"]
    assert "A" in report["plans"][2]["weights"]
    p.open.iloc[-1, 0] = p.close.iloc[-1, 0] = np.nan
    report = run(p, RULES)
    assert report["metrics"]["unsettled"] > 0
    assert report["metrics"]["zero_recovery_return"] < report["metrics"]["net_return"]
    assert report["holdings"][0]["frozen"]
    assert not any(f["forced"] and f["symbol"] == "A" for f in report["fills"])


def test_missing_history_benchmark_and_malformed_scores_fail_closed():
    panel = sample()
    with pytest.raises(ValueError, match="行业"):
        run(panel, {**RULES, "sector_mode": "required"})
    with pytest.raises(ValueError, match="对齐"):
        run(panel, RULES, scores=panel.close.iloc[::-1])
    with pytest.raises(ValueError, match="有限"):
        run(panel, RULES, scores=panel.close * np.inf)
    with pytest.raises(ValueError):
        run(panel, RULES, timing=panel.close)
    with pytest.raises(ValueError):
        run(panel, {**RULES, "future": True})
    panel.qqq = None
    assert "QQQ" not in run(panel, RULES)["groups"]
    panel.spy.iloc[5] = np.nan
    with pytest.raises(ValueError, match="SPY"):
        run(panel, RULES)


def test_cash_and_no_hold_rebalance_and_costs():
    p = sample()
    p.vix = p.vix * 10
    out = run(p, {**RULES, "dynamic": True, "rebalance": 5})
    assert out["metrics"]["exposure"] == out["metrics"]["net_return"] == 0
    assert out["groups"]["G0"]["exposure"] > 0
    assert out["plans"][-1]["action"] == "hold"
    assert out["plans"][-1]["weights"] == {}
    assert out["metrics"]["cost"] == 0
    assert run(p, RULES)["stress"]["zero"]["net_return"] > run(p, RULES)["metrics"]["net_return"]


def test_member_withdrawal_and_unknown_industry_pause_new_exposure():
    p = sample(True)
    p.members.iloc[5:, 0] = False
    p.sectors.iloc[7:9, 2] = ""
    report = run(p, {**RULES, "min_sector_size": 1, "sector_fraction": 1., "min_coverage": 1.})
    assert report["plans"][1]["coverage"] == pytest.approx(2 / 3)
    assert not report["eligible"]
    assert not report["plans"][1]["weights"]
    assert "A" not in report["plans"][2]["weights"]


def test_static_tied_rank_uses_symbol_and_multifactor_matches_scores():
    from evoquant.services.research_panel import Panel
    from evoquant.services.strength import scores
    p = sample()
    for attr in ("close", "open", "volume"):
        df = getattr(p, attr)
        setattr(p, attr, df.iloc[:, ::-1])
    tied = run(p, RULES, scores=p.close * 0.)
    assert sorted(tied["plans"][0]["weights"]) == ["A", "B"]
    dates = pd.bdate_range("2024-01-01", periods=65).strftime("%Y-%m-%d")
    frame = pd.DataFrame(np.random.default_rng(1).normal(0, 1, (65, 8)).cumsum(axis=0)+100.,
                         index=dates, columns=list("ABCDEFGH"))
    long_panel = SimpleNamespace(
        open=frame, close=frame, volume=frame*1e5, spy=frame.A,
        qqq=frame.D, vix=frame.D/5, sectors=None, members=None)
    report = run(long_panel, {"ranking": "legacy", "max_positions": 3})
    match = scores(Panel(frame, long_panel.volume, frame.A), 60)
    assert set(report["plans"][0]["weights"]) == set(match.index[:3])


def test_low_universe_overlap_is_not_complete_industry_coverage():
    p = sample(True)
    p.members.attrs["coverage"] = [1.] * len(p.close)
    p.members.attrs["coverage"][4] = .6
    report = run(p, RULES)
    assert report["plans"][0]["coverage"] == .6
    assert report["plans"][0]["weights"] == {}
    assert not report["eligible"]


def test_drawdown_cuts_on_unscheduled_day_and_prevents_lookahead():
    p = sample()
    p.close.iloc[6:] *= .6
    p.open.iloc[7:] *= .6
    report = run(p, {**RULES, "rebalance": 10, "dynamic": True})
    assert "回撤" in report["plans"][1]["reason"]
    assert report["plans"][1]["session"] == p.close.index[6]
    sells = [f for f in report["fills"] if f["side"] == "sell" and not f["forced"]]
    assert sells[0]["session"] == p.close.index[7]
    assert report["metrics"]["max_drawdown"] > .15


def test_first_drawdown_cut_wins_over_scheduled_rotation():
    p = sample()
    p.vix.iloc[4] = 31.
    p.close.iloc[6:, :2] *= .5
    p.open.iloc[7:, :2] *= .5
    report = run(p, {**RULES, "dynamic": True, "rebalance": 2})
    before, trigger, after = report["curve"][:3]
    assert before["drawdown"] < .15 <= trigger["drawdown"]
    # 原持仓 A、B 都落选。即使市场预算回升，首次保护也不能换入 C、D。
    assert report["plans"][1]["weights"] == {}
    assert after["exposure"] == pytest.approx(0.)
    orders = [t for t in report["fills"] if t["signal_date"] == trigger["session"]]
    assert {(t["symbol"], t["side"]) for t in orders} == {("A", "sell"), ("B", "sell")}
    # 风险持续期间，后续定期调仓可以在减半的预算内重新建仓。
    assert 0 < sum(report["plans"][2]["weights"].values()) <= .5


@pytest.mark.parametrize("rebalance", [2, 10])
def test_drawdown_cut_halves_shares_on_open_gap_and_cancels_halted_sale(rebalance):
    p = sample()
    p.vix.iloc[4] = 31.
    p.close.iloc[6:, :2] *= .5
    p.open.iloc[7:, :2] *= .5
    # 两只旧仓排名不变。A 次开大幅跳空，B 停牌一天。
    p.open.iloc[7, 0] = p.close.iloc[6, 0] * .1
    p.open.iloc[7, 1] = p.close.iloc[7, 1] = np.nan
    report = run(p, {**RULES, "dynamic": True, "rebalance": rebalance}, scores=p.close * 0.)
    trigger, after = report["snapshots"][1:3]
    before = {h["symbol"]: h["shares"] for h in trigger["holdings"]}
    assert {h["symbol"]: h["shares"] for h in after["holdings"]} == pytest.approx(
        {"A": before["A"] / 2, "B": before["B"]})
    orders = [t for t in report["fills"] if t["session"] == after["session"]]
    assert [(t["symbol"], t["side"], t["signal_date"]) for t in orders] == [
        ("A", "sell", trigger["session"])]
    assert any(c["session"] == after["session"] and c["symbol"] == "B"
               for c in report["cancellations"])
    assert not any(t["session"] == p.close.index[8] for t in report["fills"])


def test_missing_timing_cannot_enter_and_is_counted():
    p = sample()
    signals = p.close * 0. + 1.
    signals.iloc[4, 0] = np.nan
    report = run(p, RULES, signals)
    assert report["plans"][0]["weights"] == {"B": .5}
    assert report["plans"][0]["timing_coverage"] == .75
    assert report["plans"][1]["timing_coverage"] == 1.


def test_equal_weight_rebalance_matches_two_day_cash_flows():
    p = sample()
    p.open.iloc[-2:] = p.close.iloc[-2:] = 100.
    p.open.iloc[-1, 0] = 200.
    rules = {**RULES, "rebalance": 1, "start": p.close.index[-2],
             "initial_cash": 4006., "fee_rate": .001, "slippage": .0005}
    actual = run(p, rules)["groups"]["B"]
    # 首日每只买 1000 元。次日 A 翻倍，开盘卖出 750 元恢复等权，净款补买其余三只。
    cost = .0015
    reinvested = 750 * (1 - cost) / (1 + cost)
    # 收盘 A 回到 100 元，剩余 6.25 股。全组合按收盘价结算，再扣一次卖出成本。
    closing_value = 625 + 3000 + reinvested
    turnover = 4000 + 750 + reinvested + closing_value
    assert actual["trades"] == 12
    assert actual["fee"] == pytest.approx(turnover * rules["fee_rate"])
    assert actual["slippage"] == pytest.approx(turnover * rules["slippage"])
    assert actual["net_return"] == pytest.approx(closing_value * (1 - cost) / rules["initial_cash"] - 1)


def test_each_filled_share_and_fee_reconciles_with_daily_snapshots():
    p = sample()
    p.open.iloc[10, 0] = p.close.iloc[10, 0] = np.nan
    report = run(p, RULES)
    cash = report["config"]["initial_cash"]
    shares = dict.fromkeys(p.close.columns, 0.)
    for snapshot in report["snapshots"]:
        for fill in report["fills"]:
            if fill["forced"] or fill["session"] != snapshot["session"]:
                continue
            sign = 1 if fill["side"] == "buy" else -1
            cash -= sign * fill["price"] * fill["shares"] + fill["fee"] + fill["slippage"]
            shares[fill["symbol"]] += sign * fill["shares"]
            assert cash >= -1e-8
        observed = {h["symbol"]: h["shares"] for h in snapshot["holdings"]}
        assert snapshot["cash"] == pytest.approx(cash, abs=1e-8)
        assert snapshot["equity"] == pytest.approx(cash + sum(h["value"] for h in snapshot["holdings"]))
        for symbol, count in shares.items():
            assert observed.get(symbol, 0.) == pytest.approx(count, abs=1e-8)
