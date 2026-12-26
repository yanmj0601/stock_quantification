"""组合跨起点评价只使用人工构造的账户摘要。"""
from copy import deepcopy
import json

import numpy as np
import pytest

from evoquant.lab.portfolio_rebalance.scoring import evaluate


def phases(annual=.15, drawdown=.20, *, turnover=40., underwater=252):
    return [dict(offset=i, metrics=dict(annual=annual, excess=annual-.10,
                                       max_drawdown=drawdown, exposure=.50, turnover=turnover,
                                       winning_folds=2, underwater_days=underwater),
                 annual_double=.125) for i in range(20)]


def test_fixed_scales_weights_and_data_block():
    rows = phases()
    before = deepcopy(rows)
    result = evaluate(rows, phases(.14), phases(.12, .25, turnover=80., underwater=504))
    assert rows == before and result['passed'] and not result['reasons']
    assert result['improved'] and result['challenge'] and result['reaches_a5']
    assert not result['data_eligible']
    s = result['summary']
    assert s['mean_annual'] == s['median_annual'] == s['worst_annual'] == .15
    assert s['mean_drawdown'] == s['worst_drawdown'] == .2
    assert s['within_limit'] == s['beats_spy'] == s['double_wins'] == 20
    assert s['beat_a5'] == s['beat_a6'] == s['fold_wins'] == 20
    assert s['mean_turnover'] == 40.
    values = (75., 62.5, 75., 100., (62.5 + 100 + 75) / 3)
    assert list(result['dimensions'].values()) == pytest.approx(values)
    for style, weights in [('balanced', (25, 15, 25, 20, 15)),
                           ('growth', (35, 20, 15, 15, 15)),
                           ('defensive', (15, 15, 35, 20, 15))]:
        target = sum(v*w for v, w in zip(values, weights, strict=True)) / 100
        assert result['scores'][style] == pytest.approx(target)
    json.dumps(result, ensure_ascii=False, allow_nan=False)


def test_gate_inclusive_counts_and_strict_return_comparisons():
    rows = phases(drawdown=.30)
    for r in rows[:4]:
        r['metrics'].update(max_drawdown=.35, annual=.10, excess=0., winning_folds=1)
    rows[0]['metrics']['exposure'] = .20
    for r in rows[:6]:
        r['annual_double'] = .10
    result = evaluate(rows, phases(.17), phases(.13, .35))
    s = result['summary']
    assert result['passed'] and result['improved']
    assert not result['reaches_a5'] and not result['challenge']
    assert s['within_limit'] == s['beats_spy'] == s['fold_wins'] == 16
    assert s['double_wins'] == 14
    assert s['tail_drawdown'] == pytest.approx(.35)
    assert s['tail_annual'] == .1
    for change in (dict(max_drawdown=.301), dict(annual=.10, excess=0.),
                   dict(winning_folds=1), dict(exposure=.199)):
        trial = deepcopy(rows)
        trial[4]['metrics'].update(change)
        failed = evaluate(trial, phases(.13), phases(.11))
        assert not failed['passed'] and failed['reasons'] and not failed['improved']
    rows[6]['annual_double'] = .10
    assert not evaluate(rows, phases(.13), phases(.11))['passed']


def test_tail_losses_cannot_be_hidden_by_many_wins():
    rows = phases()
    for row in rows[:4]:
        row['metrics'].update(annual=-.20, excess=-.30)
    result = evaluate(rows, phases(.14), phases(.12))
    assert result['summary']['beats_spy'] == 16
    assert result['summary']['mean_annual'] < result['summary']['mean_spy']
    assert result['summary']['median_annual'] == .15
    assert not result['passed'] and result['reasons']
    assert not result['improved'] and not result['challenge']
    assert all(0 <= x <= 100 for x in result['scores'].values())


def test_paired_wins_and_special_requirements_are_independent_of_total_score():
    a5, a6 = phases(.15), phases(.14)
    a5[0]['metrics'].update(annual=.14, excess=.04)
    a5[1]['metrics'].update(annual=.16, excess=.06)
    result = evaluate(phases(), a5, a6)
    assert result['summary']['beat_a5'] == 1 and result['challenge']
    tie = evaluate(a6, a5, a6)
    assert tie['passed'] and not tie['improved']
    assert tie['summary']['beat_a6'] == 0
    assert not evaluate(phases(drawdown=.21), a5, a6)['improved']
    rows = phases()
    a6[0]['metrics']['max_drawdown'] = .4
    for row in rows[:2]:
        row['metrics']['max_drawdown'] = .35
    result = evaluate(rows, a5, a6)
    assert result['passed'] and not result['improved'] and not result['challenge']


def test_numeric_array_scalars_survive_json_roundtrip_without_score_drift():
    rows = phases()
    expected = evaluate(rows, phases(.14), phases(.12))
    rows[1]['metrics']['winning_folds'] = np.int64(2)
    rows[2]['metrics']['turnover'] = np.float64(40)
    assert json.loads(json.dumps(evaluate(rows, phases(.14), phases(.12)))) == expected
    rows[3]['metrics']['exposure'] = True
    with pytest.raises(ValueError):
        evaluate(rows, phases(.14), phases(.12))


@pytest.mark.parametrize('case', ('missing', 'order', 'duplicate', 'benchmark', 'nan', 'bad_count'))
def test_reject_missing_or_misaligned_evidence(case):
    rows, a5, a6 = phases(), phases(.14), phases(.12)
    if case == 'missing':
        a6.pop()
    elif case == 'order':
        rows.reverse()
    elif case == 'duplicate':
        a5[1]['offset'] = 0
    elif case == 'benchmark':
        a5[0]['metrics']['excess'] += .02
    elif case == 'nan':
        rows[2]['annual_double'] = float('nan')
    else:
        rows[2]['metrics']['winning_folds'] = 4
    with pytest.raises(ValueError):
        evaluate(rows, a5, a6)
