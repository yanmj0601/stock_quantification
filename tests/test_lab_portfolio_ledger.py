from __future__ import annotations

import numpy as np
import pytest

from evoquant.lab.portfolio.ledger import Ledger


def test_next_open_fixed_shares_then_sell():
    ledger = Ledger(["A"], initial_cash=1000, fee_rate=.001, slippage=0)
    ledger.mark("D0", [100])
    ledger.plan("D0", [.5], "试仓")
    assert not ledger.fills
    ledger.execute("D1", [100])
    assert ledger.cash == 499.5
    assert ledger.shares.tolist() == [5]
    assert ledger.mark("D1", [110]) == 1049.5
    ledger.execute("D2", [120])
    ledger.mark("D2", [115])
    assert len(ledger.fills) == 1
    assert ledger.shares.tolist() == [5]
    ledger.plan("D2", [0], "退出")
    ledger.execute("D3", [110])
    assert ledger.cash == pytest.approx(1048.95)
    assert ledger.fills[1]["signal_date"] == "D2"
    assert ledger.fills[1]["fee"] == pytest.approx(.55)
    assert ledger.fills[1]["side"] == "sell"


def test_freeze_spends_budget_and_cancelled_signal_does_not_repeat():
    ledger = Ledger(["A", "B"], initial_cash=1000, fee_rate=0, slippage=0)
    ledger.mark("D0", [100, 50])
    ledger.plan("D0", [.6, 0], "持仓")
    ledger.execute("D1", [100, 50])
    ledger.mark("D1", [100, 50])
    ledger.plan("D1", [0, .8], "换仓")
    ledger.execute("D2", [np.nan, 50])
    assert ledger.shares.tolist() == [6, 4]
    assert ledger.cancellations[0]["symbol"] == "A"
    assert ledger.cash == 200
    assert ledger.mark("D2", [np.nan, 50]) == 1000
    ledger.execute("D3", [50, 50])
    assert ledger.mark("D3", [50, 50]) == 700
    assert ledger.shares.tolist() == [6, 4]
    ledger.settle("D3", [np.nan, 50])
    assert ledger.cash == 400
    assert ledger.shares.tolist() == [6, 0]
    assert ledger.fills[-1]["forced"]


@pytest.mark.parametrize("weights", [[np.inf], [-.1], [1.01], [np.nan], [.1,.2]])
def test_bad_weights_refused(weights):
    ledger = Ledger(["A"], initial_cash=1000, fee_rate=0, slippage=0)
    ledger.mark("D0", [100])
    with pytest.raises(ValueError):
        ledger.plan("D0", weights, "无效")


def test_scale_buys_and_sell_before_buy():
    ledger = Ledger(["A", "B"], initial_cash=1000, fee_rate=.001, slippage=.001)
    ledger.mark("D0", [100, 100])
    ledger.plan("D0", [0, 1], "建仓")
    with pytest.raises(ValueError):
        ledger.execute("D0", [100, 100])
    ledger.execute("D1", [100, 100])
    assert ledger.shares[1] == pytest.approx(10/1.002)
    assert ledger.cash == pytest.approx(0)
    ledger.mark("D1", [100, 100])
    ledger.plan("D1", [1, 0], "换仓")
    ledger.execute("D2", [100, 100])
    assert [f["side"] for f in ledger.fills] == ["buy","sell","buy"]
    assert ledger.cash >= 0
    assert ledger.fills[2]["slippage"] == ledger.fills[2]["fee"]
    assert ledger.shares[1] == 0
    assert ledger.mark("D2", [100, 100]) + ledger.fees + ledger.slippage == pytest.approx(1000)


def test_frozen_stock_occupies_a_slot_and_its_sector_budget():
    def swap(slots):
        ledger = Ledger(["A", "B", "C"], initial_cash=1000, fee_rate=0, slippage=0)
        ledger.mark("D0", [100, 100, 100])
        ledger.plan("D0", [.3, 0, 0], "持仓")
        ledger.execute("D1", [100, 100, 100])
        ledger.mark("D1", [100, 100, 100])
        ledger.plan("D1", [0, .4, .4], "换仓", slots=slots, sectors=["X", "X", "Y"], sector_cap=.4)
        ledger.execute("D2", [np.nan, 100, 100])
        return ledger
    assert swap(3).shares.tolist() == pytest.approx([3., 1., 4.])
    assert swap(2).shares.tolist() == pytest.approx([3., 0., 4.])
    assert swap(1).shares.tolist() == pytest.approx([3., 0., 0.])


def test_entry_turnover_cap_does_not_block_risk_exit():
    ledger = Ledger(["A", "B"], initial_cash=1000, fee_rate=0, slippage=0)
    ledger.mark("D0", [100, 100])
    ledger.plan("D0", [1, 0], "持仓")
    ledger.execute("D1", [100, 100])
    ledger.mark("D1", [100, 100])
    ledger.plan("D1", [0, 1], "调仓", buy_cap=.2)
    ledger.execute("D2", [100, 100])
    assert ledger.shares.tolist() == pytest.approx([0., 2.])
    assert ledger.cancellations[0]["filled_fraction"] == pytest.approx(.2)
