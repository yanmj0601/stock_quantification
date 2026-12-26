"""用微型行情验证决策和成交的时间边界。"""
import numpy as np
import pandas as pd
import pytest

from evoquant.lab.data import Panel
from evoquant.lab.formula import calculate
from evoquant.lab.timing import simulate, diagnostics


def panel(values):
    days = pd.date_range("2020-01-01", periods=len(values)).strftime("%Y-%m-%d")
    bars = pd.DataFrame({"ABC": values}, index=days, dtype=float)
    spy = pd.Series(100., index=days)
    return Panel(bars, bars, bars, bars, bars, spy, spy, spy / 5)


def test_causal_windows_reset_after_halt():
    p = panel([1, 2, 3, None, 5, 6, 7])
    got = calculate(p, "mean(close, 2) + lag(close, 1)")
    np.testing.assert_allclose(got.ABC, [np.nan, 2.5, 4.5, np.nan, np.nan, 10.5, 12.5])
    assert np.isnan(calculate(p, "lag(close, 2)").ABC.iloc[4])
    assert calculate(p, "where(close > mean(close, 2), 1, 0)").ABC.iloc[2] == 1
    for expr in ("open('/tmp/a')", "close.iloc[-1]", "lag(close, -1)", "close.shift(-1)",
                 "close.__class__", "mean(close, 0)", "x", "1/0", "10**99999"):
        with pytest.raises(ValueError):
            calculate(p, expr)


def test_replay_next_open_frozen_recovery_and_actions():
    p = panel([10, 10, 10, None, 6, 6, 6, 6])
    targets = pd.DataFrame({"ABC": [.5, 1., 0., np.nan, .5, 0., np.nan, np.nan]}, index=p.close.index)
    result = simulate(p, targets, 0)
    assert result.equity[:, 0].tolist() == pytest.approx([1, 1, 1, 1, .6, .6, .6, .6])
    assert [x['action'] for x in result.fills[0]] == ['建仓', '加仓', '减仓', '清仓']
    assert result.fills[0][0]['session'] == '2020-01-02'
    assert result.fills[0][0]['signal_date'] == '2020-01-01'
    assert result.cancelled == 1
    report = diagnostics(p, result)
    assert report['breakdown']['entry_samples_5'] == 0
    assert report['metrics']['reductions'] == 1
    with pytest.raises(ValueError):
        simulate(p, targets * 2, 0)


def test_no_daily_reset_and_fees():
    p = panel([10, 10, 20, 20, 20, 20])
    result = simulate(p, p.close * 0 + .5, .001)
    assert len(result.fills[0]) == 1
    assert result.equity[-1, 0] == pytest.approx(1 + .5 / 1.0005 * .999)


def test_training_report_serializes_numeric_results():
    import json
    p = panel([10, 10, 20, 20, 20, 20])
    report = diagnostics(p, simulate(p, p.close * 0 + .5, .001))
    json.dumps(report, allow_nan=False)


def test_future_changes_cannot_change_previous_actions():
    a = panel([10, 12, 11, 14, 10, 9, 10, 6, 5, 8, 9, 10])
    b = panel([10, 12, 11, 14, 10, 9, 10, 6, 99, 99, 99, 99])
    expression = 'where(close>mean(close,2),1,0.5)'
    x, y = [simulate(p, calculate(p, expression), .0015) for p in (a, b)]
    assert x.signals.iloc[:8].equals(y.signals.iloc[:8])
    np.testing.assert_array_equal(x.equity[:8], y.equity[:8])
    assert all(diagnostics(a, x)['breakdown'][k + '_samples_5'] == 0 for k in ('entry', 'add', 'reduce', 'exit'))
