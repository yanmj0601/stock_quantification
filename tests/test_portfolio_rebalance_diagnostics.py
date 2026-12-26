"""封存后的单项对照保留其他参数，日历统计只读已算好的训练指标。"""
import pytest
from evoquant.lab.portfolio_rebalance.models import Rule


def test_remove_one_feature_only():
    from tools.diagnose_portfolio_rebalance import contrasts

    r = Rule(mode="hybrid", batches=2, review=5, trend_days=60, retain=12)
    rows = contrasts(r)
    assert rows["取消分批"] == Rule(mode="event", review=5, trend_days=60, retain=12)
    assert rows["取消事件"] == Rule(mode="staggered", batches=2, retain=12)
    assert rows["取消均线延留"] == r.model_copy(update={"trend_days": 0})
    assert len(rows) == 3
    a = Rule(mode="staggered", batches=4, defense="blended", retain=12)
    assert contrasts(a)["取消分批"] == Rule(retain=12, defense="blended")
    assert contrasts(a)["只用分档保护"] == a.model_copy(update={"defense": "staged"})


def test_offsets_with_the_same_rotation_share_a_calendar():
    from tools.diagnose_portfolio_rebalance import calendar_summary

    phases = [dict(offset=i, metrics=dict(annual=i/100, max_drawdown=.20, unsettled=0,
                                       zero_recovery_return=.10), annual_double=.05) for i in range(20)]
    result = calendar_summary(Rule(mode="staggered", batches=4), phases, 252)
    assert len(result["calendars"]) == 5
    assert result["calendars"][2]["offsets"] == [2, 7, 12, 17]
    assert result["calendars"][2]["mean_annual"] == pytest.approx(.095)
    assert result["cash_annual"] == pytest.approx(.10)
