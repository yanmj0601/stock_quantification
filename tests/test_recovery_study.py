"""新研究不放开止损，也不把撤单当作已退出。"""
import numpy as np
import pandas as pd

from evoquant.lab.recovery import Policy, describe, intents
from evoquant.lab.timing import simulate
from test_lab_timing import panel


def run_case(prices, weights, policy, bands=None):
    p = panel(prices)
    raw = pd.DataFrame({'ABC': weights}, index=p.close.index)
    bands = raw if bands is None else pd.DataFrame({'ABC': bands}, index=raw.index)
    targets = intents(p, raw, bands, policy, stop=.18)
    return simulate(p, targets, .0015, stop=.18)


def test_reentry_requires_actual_stop_fill_and_confirmation():
    weights = [1, 1, .5, .5, .8, 1, 1]
    prices = [100, 100, 80, 79, 80, 97, 99]
    original = run_case(prices, weights, Policy(False, False))
    guarded = run_case(prices, weights, Policy(True, False))
    assert original.fills[0][2]['session'] == '2020-01-05'
    assert [f['action'] for f in guarded.fills[0]] == ['建仓', '清仓', '建仓']
    assert guarded.fills[0][1]['reason'] == '硬止损'
    assert guarded.fills[0][2]['session'] == '2020-01-07'
    assert describe(guarded, panel(prices))['immediate_reentries'] == 0
    assert describe(original, panel(prices))['immediate_reentries'] == 1


def test_cancelled_stop_never_arms_reentry_block():
    result = run_case([100, 100, 80, None, 96, 105], [1, 1, .5, None, .8, 1], Policy(True, False))
    assert [f['action'] for f in result.fills[0]] == ['建仓', '减仓']
    assert result.cancelled == 1


def test_confirmation_band_keeps_quantity_until_opposite_trigger():
    prices = [100, 101, 102, 97, 90, 94, 96, 103, 104]
    signal = [1, .8, 1, .5, .5, .8, 1, 1, 1]
    bands = [1, .8, 1, .8, .5, .8, .8, 1, 1]
    r = run_case(prices, signal, Policy(False, True), bands)
    assert [f['weight'] for f in r.fills[0]] == [1., .5, 1.]
    assert [f['session'] for f in r.fills[0]] == ['2020-01-02','2020-01-06','2020-01-09']
    other = run_case(prices[:-2] + [54, 53], signal[:-2] + [.5, .5], Policy(False, True), bands[:-2] + [.5, .5])
    np.testing.assert_array_equal(r.equity[:7], other.equity[:7])


def test_no_confirmation_spanning_a_gap_or_stale_price():
    r = run_case([100, 100, 75, 73, None, 105, 106, 107], [1, 1, .5, .5, None, None, 1, 1], Policy(True, True))
    assert [f['session'] for f in r.fills[0]] == ['2020-01-02','2020-01-04','2020-01-08']
    assert np.isnan(r.signals.iloc[4, 0])


def test_four_way_study_archives_only_diagnostic_rounds(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from evoquant.lab.artifacts import read_round
    from evoquant.lab.control import Journal
    from evoquant.lab.runner import protocol
    from tools import run_recovery_study as run

    p = panel([100] * 61 + [78, 75, 90, 101, 105, 108, 100])
    log = Journal(tmp_path)
    engine = SimpleNamespace(root=tmp_path, identity='snapshot', panel=p, signals=p.close * 0 + 1.)
    monkeypatch.setattr(run, 'snapshot', lambda root: 'snapshot')
    run.study(log, 'pairs', engine)
    state = log.raw('pairs')
    assert state['used'] == 4 and len(state['rounds']) == 4
    assert state['protocol'] != protocol()
    assert state['status'] == 'no_candidate' and not state['selected']
    assert all(not r['qualified'] for r in state['rounds'])
    for r in state['rounds']:
        report = read_round(log, 'pairs', r['version'])
        assert report['research_only'] and report['metrics'] == r['metrics']
        assert report['recovery']['stops'] == 1
    run.study(log, 'pairs', engine)
    assert log.raw('pairs') == state

    from tools import compare_recovery_accounts as compare
    monkeypatch.setattr(compare, 'Engine', lambda root: engine)
    monkeypatch.setattr(compare, 'snapshot', lambda root: 'snapshot')
    result = compare.compare(log, 'pairs', tmp_path)
    assert result['comparisons']['C-hold']['all']['wins'] == 0
    assert log.raw('pairs') == state
    compare.record(log, result)
    compare.record(log, result)
    saved = log.raw('pairs')
    assert saved['rounds'] == state['rounds'] and saved['status'] == 'no_candidate'
    assert len(saved['events']) == len(state['events']) + 1
    assert saved['events'][-1]['role'] == 'analyst'


def test_paired_comparison_counts_ties_and_trims_same_accounts():
    from tools.compare_recovery_accounts import paired
    base = np.array([[1., 2., 3., 4., 5., 6., 7., 8.]])
    candidate = base + [[1., 2., 3., 4., 5., -1., 0., 0.]]
    result = paired(candidate, base)
    assert (result['wins'], result['ties'], result['losses']) == (5, 2, 1)
    assert np.isclose(result['median_gain'], 1.5)
    assert np.isclose(result['mean_gain_ex_top5'], -1 / 3)
    # 不可使用全市场净值回撤代替逐股回撤。
    metrics = paired(np.array([[1., 2.], [1., 1.]]), np.array([[1., 1.], [.5, 2.]]))
    assert metrics['lower_drawdown'] == 1
    assert np.isclose(metrics['median_drawdown'], .25)


def test_diagnostic_splits_keep_original_entry_and_hard_stop():
    from tools.compare_recovery_accounts import split_adjustments
    p = panel([100, 100, 100, 80, 81, 90, 92])
    raw = pd.DataFrame({'ABC': [1, .5, .8, .5, .5, .5, 1]}, index=p.close.index)
    bands = pd.DataFrame({'ABC': [.8, .8, .8, .8, .8, .5, 1]}, index=p.close.index)
    parts = split_adjustments(p, raw, bands, .18)
    np.testing.assert_allclose(parts['neutral_hold'].ABC, [1, .5, np.nan, 0, .5, .5, 1])
    np.testing.assert_allclose(parts['wider_only'].ABC, [1, .8, .8, 0, .5, .5, 1])
