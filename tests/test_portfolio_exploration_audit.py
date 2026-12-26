"""封存后的组合比较不得改变训练反馈或提前读取尚未结束的组。"""
import pytest

from tools.audit_portfolio_exploration import rolling, finalists, sealed


def test_rolling_uses_all_calendar_windows_and_initial_equity():
    doc = dict(config=dict(initial_cash=100.),
               curve=[dict(equity=x, spy=y) for x, y in [(110., 101.), (115., 102.), (102., 103.)]])
    result = rolling(doc, 2)
    assert result["count"] == 2 and result["win_rate"] == .5
    assert result["worst"] == pytest.approx(102/110 - 103/101)
    assert rolling(doc, 252)["win_rate"] is None


def test_unfinished_or_different_groups_cannot_be_combined():
    states = [dict(status="no_candidate", inflight=None,
                   portfolio_study=dict(experiment="X", group=g),
                   used=1, budget=1, rounds=[{}]) for g in "ABC"]
    assert sealed(states)
    states[1]["status"] = "active"
    assert not sealed(states)
    states[1]["status"] = "no_candidate"
    states[0]["portfolio_study"]["experiment"] = "Y"
    assert not sealed(states)


def test_diagnostic_comparison_deduplicates_and_respects_numerical_gate():
    def row(name, score, ok=True):
        return dict(label=name, passed=ok, scores=dict(balanced=score, growth=score, defensive=score))
    rows = [row("A1", 72), row("C1", 72), row("B1", 99, False)]
    assert set(finalists(rows).values()) == {"A1"}
    assert set(finalists(rows[2:]).values()) == {None}


def test_full_phase_audit_covers_each_offset_once_and_keeps_random_controls():
    from tools.audit_portfolio_exploration import scenarios
    controls = scenarios(20)
    assert [t["offset"] for t in controls if "offset" in t] == list(range(20))
    assert [t["random_seed"] for t in controls if "random_seed" in t] == list(range(5))
    assert scenarios(1)[0] == {"offset": 0}
