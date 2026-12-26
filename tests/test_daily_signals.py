"""五档日信号只用收盘前已知信息，反馈从下一开盘起算。"""
import numpy as np
import pytest

from evoquant.research.daily_signals import classify, feedback, episode_starts


def test_labels_respect_risk_orders_and_market_pause():
    f = {key: np.zeros(7, bool) for key in
         ('entry', 'pulse', 'probe', 'bear', 'broken', 'reversal', 'spring')}
    f['entry'][[0, 1, 5]] = True
    f['pulse'][[0, 5]] = True
    f['broken'][[3, 4]] = True
    f['reversal'][4] = f['bear'][4] = True
    action = np.array([1, 0, 0, 0, 0, 3, 16])
    assert classify(f, action, False).tolist() == [2, 1, 0, -1, -2, -2, 1]
    assert classify(f, np.zeros(7), True).tolist() == [0, 0, 0, -1, -2, 0, 0]


def test_feedback_next_open_direction_fees_and_gaps():
    labels = np.array([2, 1, 0, -1, -2, 0, 0])
    opening = np.full(7, 100.)
    close = np.array([50., 102., 103., 104., 99., 98., np.nan])
    weights = np.zeros(7)
    atr = np.ones(7)
    values = feedback(labels, opening, close, atr, weights, .001)
    assert values[1][0] == pytest.approx(1.798)
    assert values[1][3] == pytest.approx(.801)
    assert values[1][4] == pytest.approx(1.802)
    assert values[1][2] == pytest.approx(-3.796)
    weights[2] = 1
    assert feedback(labels, opening, close, atr, weights, .001)[1][2] == 0
    assert np.isnan(values[3][3:]).all()
    assert np.isnan(values[10]).all()
    assert np.isnan(values[1][-2:]).all()


def test_repeated_calls_do_not_multiply_episodes():
    labels = np.array([1, 1, 0, 1, 1, -2, -2])
    live = np.array([True, True, False, True, True, True, True])
    assert episode_starts(labels, live).tolist() == [True, False, False, True, False, True, False]


def test_daily_calls_do_not_depend_on_later_fills_or_bars():
    from datetime import date, timedelta

    from evoquant.research.daily_signals import daily_calls
    from evoquant.research.registry import prepare_inputs
    from evoquant.research.robot import Rules
    from evoquant.services.timing_experiment import DailyBar

    days = [date(2020, 1, 1) + timedelta(days=i) for i in range(120)]
    bars = {'A': {d: DailyBar(d, v, v+1, v-1, v, 10000.) for i, d in enumerate(days)
                  if i != 55 for v in [100.+i]}}
    cfg = Rules()
    points = [dict(kind='fill', session=days[i].isoformat(), forced=forced, target_weight=w)
              for i, w, forced in [(10, .5, False), (95, 1., False), (119, 0., True)]]

    def run(n, trades):
        market = dict(breadth=np.full(n, .7), vix=np.full(n, 15.), split_gaps=True)
        x = prepare_inputs(days[:n], bars, market, [cfg])
        return daily_calls(x, {'A': {'points': trades}}, cfg)

    full = run(120, points)
    for observed, short in zip(full, run(90, points[:1]), strict=True):
        np.testing.assert_array_equal(observed[:90], short)
    assert full[1][56, 0] == pytest.approx(156/(110+156))
    assert full[1][-1, 0] == 1.


def test_feedback_skips_missing_and_preserves_short_windows():
    inputs = np.array([100., 101., np.nan, 103., 104., 105., 106.])
    out = feedback(np.ones(7), inputs, inputs+1, np.ones(7), np.zeros(7), 0.)
    assert out[1][0] == 1 and np.isnan(out[3][0])
    assert np.isnan(out[1][1:3]).all()
    assert out[3][3] == 3


def test_confident_calls_earn_more_only_when_accurate():
    from evoquant.research.daily_signals import conviction_points

    labels = np.array([2, 1, -2, -1, 2, 1, -2, -1, 0])
    hit = np.array([1., 1., 1., 1., 0., 0., 0., 0., 1.])
    score = conviction_points(labels, hit)
    np.testing.assert_allclose(score[:-1], [2.1, .9, 2.1, .9, -3.9, -1.1, -3.9, -1.1])
    assert np.isnan(score[-1])
    assert conviction_points(np.array([1]), np.array([.7]))[0] == pytest.approx(
        conviction_points(np.array([2]), np.array([.7]))[0])


def test_confidence_requires_prior_matured_distinct_dates():
    from evoquant.research.daily_signals import prior_hit_rate

    daily = np.full(110, .8)
    daily[:5] = np.nan
    rate = prior_hit_rate(daily)
    assert np.isnan(rate[74]) and rate[75] == pytest.approx(.8)
    daily[65:] = 0
    changed = prior_hit_rate(daily)
    np.testing.assert_equal(rate[:76], changed[:76])
    assert changed[76] < rate[76]


def test_feedback_weighting_and_incomplete_window():
    from evoquant.research.daily_signals import weighted_success

    feedbacks = {1: np.array([1., 0.]), 3: np.array([-1., 2.]),
                 5: np.array([1., 1.]), 10: np.array([-1., np.nan])}
    np.testing.assert_allclose(weighted_success(feedbacks), [.5, np.nan])


def test_strong_candidates_need_evidence_in_the_same_direction():
    from evoquant.research.daily_signals import calibrate

    level = np.zeros((160, 4), int)
    level[::2] = [2, 2, -2, -2]
    live = np.ones_like(level, bool)
    success = np.tile([.8, .8, .7, .7], (160, 1))
    out, rates = calibrate(level, live, success)
    assert np.isnan(rates[2][128])
    assert out[128].tolist() == [1, 1, -1, -1]
    assert out[130].tolist() == [2, 2, -1, -1]
    success[120:] = 0
    later, _ = calibrate(level, live, success)
    np.testing.assert_array_equal(out[:131], later[:131])


def test_hindsight_distinguishes_waiting_for_results_from_missing_data():
    from evoquant.research.daily_signals import hindsight

    n = 25
    level = np.array([1, -1, 0, 0, 1, 2, -2] + [1]*(n-7))
    close = np.full(n, 100.)
    close[[5, 10, 11, 12, 13]] = [103., 102., 104., 103., 97.]
    close[6] = 103.  # 第二个信号的第五日
    close[17] = np.nan
    pos = np.zeros(n)
    pos[3] = 1
    values = {i: np.ones(n) for i in [1, 3, 5, 10]}
    values[1][:2] = -1
    values[3][0] = -1
    for v in values.values():
        v[1:4] = -2
        v[7:] = np.nan
    values[1][4] = values[5][4] = -1
    audit = hindsight(level, close, np.full(n, 100.), pos, np.ones(n), values)
    assert audit['复盘结论'][:5].tolist() == ['正确', '错误', '错误', '错误', '分歧']
    assert audit['诊断'][:4].tolist() == ['买早后上涨', '卖飞', '空仓踏空', '持仓未减']
    assert audit['复盘结论'][8] == '缺线'
    assert audit['复盘结论'][-1] == '待验证'
    assert np.isnan(audit['10日涨跌幅'][8])
    assert audit['5日涨跌幅'][0] == pytest.approx(.03)
