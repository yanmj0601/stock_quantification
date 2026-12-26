"""买卖点实验只修改候选，验证信号因果性、开盘成交与风控优先级。"""
from dataclasses import asdict
from datetime import date, timedelta
import json
from pathlib import Path

import numpy as np
import pytest

from evoquant.research.evaluation import reconcile, simulate
from evoquant.research.registry import build_strategy, config_from, prepare_inputs, version
from evoquant.research.robot import Rules
from evoquant.research.training import candidates
from evoquant.services.timing_experiment import DailyBar, replay_block


def test_timing_experiment_replays_and_does_not_change_parent():
    plan = json.loads(Path('configs/strategies/timing-entries.json').read_bytes())
    configs = candidates(Rules(), plan)
    assert len(set(map(version, configs))) == len(plan)+1
    days = [date(2020, 1, 1)+timedelta(days=i) for i in range(380)]
    bars = {'A': {d: DailyBar(d, p, p+1., p-1., p, 1000.)
                  for i, d in enumerate(days) if i != 177
                  for p in [110 + 15*np.sin(i/12) + 4*np.sin(i/4)]}}
    market = dict(breadth=np.full(len(days), .6), vix=np.full(len(days), 18.), split_gaps=True)
    x = prepare_inputs(days, bars, market, configs)
    short = prepare_inputs(days[:260], bars, market, configs)
    assert not x['signals']['reclaim'][178:188].any()
    for field in ('reclaim', 'extended', 'depressed'):
        np.testing.assert_array_equal(x['signals'][field][:260], short['signals'][field])
    base = prepare_inputs(days, bars, market, [Rules()])
    np.testing.assert_array_equal(simulate(base, Rules(), .001, 100000.)[0],
                                  simulate(x, Rules(), .001, 100000.)[0])
    for cfg in configs:
        assert config_from(asdict(cfg)) == cfg
        block = replay_block(days, bars, build_strategy(x, cfg).decide, split_gaps=True)
        reconcile(block, *simulate(x, cfg, .001, 100000.))
    with pytest.raises(ValueError):
        candidates(Rules(), [{'policy':'timing', 'exit_mode':'unknown'}])


def test_reclaim_pauses_and_deferred_exit_respects_stop():
    cfg = candidates(Rules(), [dict(policy='timing', reclaim=True, exit_mode='bounce')])[1]
    days = [date(2021, 1, 1)+timedelta(days=i) for i in range(15)]
    bars = {'A': {day: DailyBar(day, 100., 101., 99., 100., 500.) for day in days}}
    market = dict(breadth=np.ones(15), vix=np.full(15, 16.))
    x = prepare_inputs(days, bars, market, [cfg])
    x['signals']['reclaim'][5:7] = True
    x['signals']['broken'][7:] = x['signals']['reversal'][7:] = True
    x['signals']['depressed'][7:] = True
    market['vix'][5] = 40.
    x['close'][14] = 75.
    model = build_strategy(x, cfg)
    assert model.plan(5, np.zeros(1))[1][0] == 0.
    assert model.plan(6, np.zeros(1))[1][0] > 0.
    for day in range(7, 14):
        assert model.plan(day, np.ones(1))[0][0] == 0
    assert model.plan(14, np.ones(1))[0][0] == 3


def test_trade_review_separates_adds_and_skips_incomplete_windows():
    from tools.review_timing_entries import point_rows
    days = [f'2026-01-{i:02d}' for i in range(1, 11)]
    points = [dict(kind='fill', forced=forced, session=days[i], signalSession=days[i-1],
                   target_weight=target, reason='成交', price=100., fee=1.)
              for i, target, forced in [(1, .3, False), (2, 1., False), (4, 0., False), (5, 0., True)]]
    closes = np.array([100., 101., 102., 103., 104., 105., np.nan, 110., 112., 113.])
    result = list(point_rows(points, {d: i for i, d in enumerate(days)}, closes, closes-1))
    assert [r['action'] for r in result] == ['开仓', '加仓', '退出']
    assert result[0]['move1'] == pytest.approx(.01)
    assert result[0]['move3'] == pytest.approx(.03)
    assert result[0]['move5'] == pytest.approx(.05)
    assert result[1]['move5'] is None and result[2]['missed'] is None
    assert result[0]['move20'] is None
    assert result[2]['held'] == 3


def test_chase_filter_and_market_deferral_cap():
    cfg = candidates(Rules(wait=2, confirm=1), [dict(policy='timing', limit_chase=True,
                                                    exit_mode='weak_market')])[1]
    days = [date(2021, 1, 1)+timedelta(days=i) for i in range(15)]
    bars = {'A': {day: DailyBar(day, 100., 101., 99., 100., 500.) for day in days}}
    market = dict(breadth=np.full(15, .6), vix=np.full(15, 16.))
    x = prepare_inputs(days, bars, market, [cfg])
    x['signals']['entry'][5:7] = True
    x['signals']['extended'][5] = True
    x['signals']['broken'][7:] = x['signals']['reversal'][7:] = True
    model = build_strategy(x, cfg)
    assert model.plan(5, np.zeros(1))[0][0] == 0
    assert model.plan(6, np.zeros(1))[0][0] != 0
    assert model.plan(7, np.ones(1))[0][0] == 0
    assert model.plan(8, np.ones(1))[0][0] == 0
    assert model.plan(9, np.ones(1))[0][0] == 5


def test_conflicting_entry_is_blocked_only_on_confirmed_breakdown():
    parent = candidates(Rules(confirm=2), [dict(policy='timing', reclaim=True)])[1]
    cfg = candidates(parent, [{'block_conflict': True}])[1]
    assert config_from(asdict(cfg)) == cfg
    assert version(cfg) != version(parent)
    days = [date(2021, 1, 1)+timedelta(days=i) for i in range(15)]
    bars = {'A': {day: DailyBar(day, 100., 101., 99., 100., 500.) for day in days}}
    market = dict(breadth=np.full(15, .6), vix=np.full(15, 16.))
    x = prepare_inputs(days, bars, market, [cfg])
    x['signals']['reclaim'][5:10] = True
    x['signals']['broken'][5:8] = True
    x['signals']['reversal'][5:9] = True
    model = build_strategy(x, cfg)
    assert model.plan(5, np.zeros(1))[1][0] > 0
    assert model.plan(6, np.zeros(1))[1][0] == 0
    assert model.plan(7, np.ones(1))[0][0] == 5
    assert model.plan(8, np.zeros(1))[1][0] > 0
    assert build_strategy(x, parent).plan(6, np.zeros(1))[1][0] > 0


def test_frozen_execution_cancels_untradable_orders_and_freezes_valuation():
    from tools.check_timing_execution import reprice
    prices = np.array([[10.], [20.], [22.], [100.], [30.], [40.]])
    volume = np.array([[0.], [1.], [1.], [0.], [1.], [1.]])
    orders = {0: [(0, 1.)], 2: [(0, 1.)], 3: [(0, 0.)]}
    curve = reprice(prices, prices, volume, orders, {5: [0]}, 0.)
    np.testing.assert_allclose(curve[:, 0], [1., 1., 1., 1., 1., 30/22, 40/22])
