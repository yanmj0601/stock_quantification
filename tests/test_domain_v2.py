from evoquant.domain import Market, SignalSide


def test_v2_signal_enums_are_stable():
    assert SignalSide.BUY.value == "buy"
    assert SignalSide.HOLD.value == "hold"
    assert SignalSide.SELL.value == "sell"


def test_existing_markets_remain_supported():
    assert {market.value for market in Market} == {"US", "CN", "CRYPTO"}
