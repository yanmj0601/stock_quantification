from evoquant.domain import Market


def test_existing_markets_remain_supported():
    assert {market.value for market in Market} == {"US", "CN", "CRYPTO"}
