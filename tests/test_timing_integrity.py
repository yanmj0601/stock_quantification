"""执行约束、持仓估值、发布一致性与训练评分的回归测试。"""
from datetime import date, timedelta

import numpy as np
import pytest

from evoquant.research.evaluation import evaluate, simulate, candles_for, reconcile
from evoquant.research.registry import prepare_inputs, build_strategy
from evoquant.research.release import snapshot
from evoquant.research.robot import Rules, paused
from evoquant.research.segments import market_for_segments
from evoquant.services.robot_quality import diagnose
from evoquant.services.timing_experiment import DailyBar, replay_block


def sample():
    days = [date(2022, 1, 3) + timedelta(days=i) for i in range(210)]
    vix = dict.fromkeys([days[0] - timedelta(days=1), *days], 15.)
    bars = {'A': {d: DailyBar(d, p, p+.1, p-.4, p, 1_000.)
                  for i, d in enumerate(days) if i != 85
                  for p in [100 + i * .5 - 80 * (i > 85)]}}
    return days, bars, vix


def test_gap_cannot_retroactively_sell_or_hide_resumption_loss():
    days, bars, vix = sample()
    x = prepare_inputs(days, bars, market_for_segments(days, bars, vix), [Rules()])
    block = replay_block(days, bars, build_strategy(x, Rules()).decide, split_gaps=True)
    eq, marks = simulate(x, Rules(), .001, 100000.)
    reconcile(block, eq, marks)
    assert marks[0] and eq[87, 0] < eq[85, 0] * .6
    assert all(not p['forced'] or p['session'] == days[-1].isoformat() for p in marks[0])
    assert not x['signals']['pulse'][86:91].any()


def test_frozen_publication_matches_regular_fills_and_rejects_incomplete_universe():
    days, bars, vix = sample()
    x = prepare_inputs(days, bars, market_for_segments(days, bars, vix), [Rules()])
    spec = dict(gap_policy='split', symbol_split={'train':['A']}, fee_rate=.001, initial_cash=100000)
    pub = snapshot(days, bars, vix, spec, Rules(), '基线')
    expected = replay_block(days, bars, build_strategy(x, Rules()).decide, split_gaps=True)
    assert [p for p in pub['history']['A']['points'] if p['kind']=='fill'] == [
        p for p in expected['symbols']['A']['points'] if not p['forced']]
    spec['symbol_split']['train'].append('B')
    with pytest.raises(ValueError, match='缺少'):
        snapshot(days, bars, vix, spec, Rules(), '基线')


def test_zero_volume_cancels_pending_order_and_never_fills():
    days, bars, vix = sample()
    d = days[51]
    bars['A'][d] = DailyBar(d, 100., 100., 100., 100., 0.)
    x = prepare_inputs(days, bars, market_for_segments(days, bars, vix), [Rules()])
    block = replay_block(days, bars, build_strategy(x, Rules()).decide, split_gaps=True)
    reconcile(block, *simulate(x, Rules(), .001, 100000.))
    assert all(p['session'] != d.isoformat() for p in block['symbols']['A']['points'])
    assert block['symbols']['A']['cancelled_orders'] >= 1


def test_invalid_breadth_never_allows_entries():
    assert paused(dict(breadth=[np.nan], vix=[17.]), 0, Rules())


def test_weight_drifts_between_orders_and_windows_stop_at_gaps():
    points = [dict(kind='fill', session='1', target_weight=.3, price=100.)]
    bars = [['1',100.,200.,100.,200.], ['2',200.,200.,100.,100.]]
    assert diagnose(bars, points)['gross_excess'] == pytest.approx(0)
    q = diagnose(bars + [[str(i),80.,80.,80.,80.] for i in range(4,9)], points, breaks={'4'})
    assert q['entry_samples'] == 0
    assert q['gross_excess'] == pytest.approx(.14)


def test_no_active_exit_or_no_trade_cannot_win_on_passive_exposure():
    days, bars, vix = sample()
    candles = candles_for(days, bars)
    eq = np.linspace(100., 500., len(days)+1)[:, None]
    marks = [[dict(session=days[1].isoformat(), kind='fill', forced=False, target_weight=1.)]]
    result = evaluate(eq, marks, candles)
    assert result.get('eligible') is False and result['score'] < -1


def test_coverage_does_not_fall_back_to_another_strategy(monkeypatch):
    from evoquant.routes import signals
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app = FastAPI()
    signals.register_routes(app)
    monkeypatch.setattr(signals, 'read_publication', lambda: dict(
        market='US', robot_default=True, publication_id='s', history={}))
    client = TestClient(app)
    for params in ({}, {'publication_id': 's'}):
        response = client.get('/api/timing/history/US/SOXX', params=params)
        assert response.status_code == 404
        assert response.json() == {'detail': '正式机器人暂未覆盖该股票'}


def test_passive_control_pays_costs_and_includes_resumption_gap():
    from evoquant.research import evaluation
    days, bars, vix = sample()
    x = prepare_inputs(days, bars, market_for_segments(days, bars, vix), [Rules()])
    assert hasattr(evaluation, 'passive_paths')
    curves = evaluation.passive_paths(x, .001)
    assert curves[86,0] == curves[85,0]
    assert curves[87,0] < curves[85,0] * .6
    assert curves[-1,0] == pytest.approx(124.5/100 * .999 / 1.001)


def test_liquidity_filter_only_blocks_new_risk():
    days, bars, vix = sample()
    market = market_for_segments(days, bars, vix)
    market['min_turnover'] = 1_000_000
    x = prepare_inputs(days, bars, market, [Rules()])
    assert not simulate(x, Rules(), .001, 100000.)[1][0]


def test_quote_sources_checked_on_transition_instead_of_dropping_whole_symbol():
    from tools import refresh_timing_payoff_robot as refresh
    assert hasattr(refresh, 'validated_bars')
    days = ['2024-01-03', '2024-01-04']
    rows = [('A', days[0], 100, 100, 100, 100, 100, 'one'),
            ('A', days[1], 101, 101, 101, 101, 100, 'two')]
    assert len(refresh.validated_bars(rows, days)['A']) == 2
    rows[-1] = ('A', days[1], 150, 150, 150, 150, 100, 'two')
    with pytest.raises(ValueError, match='换源'):
        refresh.validated_bars(rows, days)


def test_report_includes_cost_stress_actual_hold_and_unpriced_tail():
    from evoquant.research.experiments import audit
    days, bars, vix = sample()
    bars['A'].pop(days[-1])
    x = prepare_inputs(days, bars, market_for_segments(days, bars, vix), [Rules()])
    block, summary, signals = audit(bars, x, Rules(), dict(fee_rate=.001, initial_cash=100000., borrow_rate=.08))
    assert summary['unsettled'] == 1
    assert summary['stress']['zero_recovery'] < summary['mean_net_return']
    assert summary['stress']['slippage_5bp'] < summary['mean_net_return']
    assert summary['stress']['liquid_1m'] == 0
    assert summary['evaluation']['passive']['net_return'] > 0
    assert summary['evaluation']['annual_returns']
    assert summary['evaluation']['matched']['net_return'] > 0
