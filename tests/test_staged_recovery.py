"""分阶段回补以实际成交推进，观察窗口只用于事后诊断。"""
import numpy as np
import pandas as pd
import pytest

from evoquant.lab.staged import Plan, Signals, orders, sensitivity, episodes
from evoquant.lab.timing import simulate
from test_lab_timing import panel


def replay(prices, plan, fast=None, medium=None, band=None, raw=None):
    p = panel(prices)

    def frame(values, default):
        if values is None:
            values = [default] * len(prices)
        return pd.DataFrame({'ABC': values}, index=p.close.index, dtype=float).where(p.close.notna())

    signals = Signals(frame(raw, 1.), frame(band, .8), frame(fast, 1.), frame(medium, 1.))
    intentions = orders(p, signals, plan, .18)
    return p, simulate(p, intentions, .0015, stop=.18)


def test_buy_only_after_real_exit_and_progress_once_per_fill():
    values = [100, 100, 80, 79, 80, 84, 85, 87, 89]
    p, result = replay(values, Plan(.25, True), fast=[1, 1, 0, 0, 1, 1, 1, 1, 1], band=[1] * 9)
    rows = result.fills[0]
    assert [f['weight'] for f in rows] == [1, 0, .25, .5, 1]
    assert [f['session'] for f in rows] == list(p.close.index[[1, 3, 5, 6, 7]])
    assert rows[1]['reason'] == '硬止损'
    stats = episodes(result, p)
    assert stats['full'] == 1 and stats['median_to_full'] == 4
    assert stats['restopped'] == stats['open_partial'] == 0


def test_cancelled_stop_does_not_start_probe_and_cancelled_add_does_not_advance():
    _, retained = replay([100, 100, 80, None, 99, 99], Plan(.25, False))
    assert [r['weight'] for r in retained.fills[0]] == [1]
    p, result = replay([100, 100, 80, 78, 80, None, 84, 86, 87], Plan(.25, False),
                       band=[1] * 9)
    assert result.cancelled == 1
    assert [r['weight'] for r in result.fills[0]] == [1, 0, .25, .5, 1]
    assert result.fills[0][-2]['session'] == p.close.index[7]


def test_second_stop_resets_ladder_and_has_priority_over_add():
    p, result = replay([100, 100, 80, 78, 80, 64, 60, 62, 63], Plan(.25, False),
                       medium=[0, 0, 0, 0, 0, 1, 0, 0, 0])
    assert [r['weight'] for r in result.fills[0]] == [1, 0, .25, 0, .25]
    stats = episodes(result, p)
    assert stats['restopped'] == 1 and stats['open_partial'] == 1
    assert stats['unrecovered'] == 0


def test_no_lookahead_or_trade_during_rewarm():
    prices = [100, 100, 80, 79, None, 90, 100, 106, 109]
    plan = Plan(.5, True)
    raw = [1, 1, .5, .5, None, None, 1, 1, 1]
    fast = [1, 1, 0, 0, None, 1, 1, 1, 1]
    p, result = replay(prices, plan, fast=fast, raw=raw)
    assert result.fills[0][2]['session'] == p.close.index[7]
    _, other = replay(prices[:-2] + [30, 45], plan, fast=fast, raw=raw)
    np.testing.assert_array_equal(other.equity[:7], result.equity[:7])
    assert result.fills[0][2]['weight'] == .5
    with pytest.raises(ValueError):
        Plan(.3, True)


def test_data_stress_marks_only_unpriced_stock_portion_at_zero():
    p, result = replay([100, 100, 100, None], Plan(.5, False), raw=[.5] * 4)
    data = sensitivity(result, p)
    assert data['unpriced_positions'] == 1
    assert data['terminal_zero_nav'] == pytest.approx(1 - .5 * 1.0015 / 1.00075)
    assert data['full_history'] is None
    assert data['drop_early_end'] is None


def test_common_stop_comparison_is_paired_and_cut_at_boundaries():
    from evoquant.lab.staged import compare
    p, a = replay([100, 100, 80, 78, 82] + [90] * 40, Plan(.25, False))
    _, b = replay([100, 100, 80, 78, 82] + [90] * 40, Plan(.5, False))
    stats = compare(a, b, p)
    assert stats['common_exits'] == 1 and stats['losses'] == 1
    assert stats['after_exit']['5']['n'] == 1 and stats['after_exit']['20']['n'] == 0
    assert stats['after_exit']['5']['mean'] == pytest.approx(
        a.equity[8, 0] / a.equity[3, 0] - b.equity[8, 0] / b.equity[3, 0])


def test_study_runs_fixed_plans_and_cannot_promote(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from evoquant.lab.artifacts import read_round
    from evoquant.lab.control import Journal
    from tools import run_staged_recovery as run

    p = panel([100] * 62 + [78, 77, 76, 81, 90, 103, 106, 110, 111])
    engine = SimpleNamespace(root=tmp_path, identity='frozen', panel=p, signals=p.close * 0 + 1.)
    monkeypatch.setattr(run, 'snapshot', lambda root: 'frozen')
    log = Journal(tmp_path)
    run.study(log, 'ladder', engine)
    state = log.raw('ladder')
    assert state['used'] == len(state['rounds']) == 4
    assert state['status'] == 'no_candidate' and state['selected'] is None
    for r in state['rounds']:
        result = read_round(log, 'ladder', r['version'])
        assert result['research_only'] and not r['qualified']
        assert result['comparison']['common_exits'] == 1
        assert result['controls']['C']['metrics']['exits'] == 1
        assert result['metrics']['exits'] == 1
        assert result['sensitivity']['full_history']['count'] == 1
    run.study(log, 'ladder', engine)
    assert log.raw('ladder') == state
