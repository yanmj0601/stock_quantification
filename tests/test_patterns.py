"""隔离各识别方法，检查确认延迟、跨周边界及回放一致性。"""
from datetime import date, timedelta
from dataclasses import asdict
import json
from pathlib import Path

import numpy as np
import pytest

from evoquant.research.evaluation import reconcile, simulate
from evoquant.research.patterns import adx_direction, swing_direction, weekly_direction
from evoquant.research.regimes import RegimeRules
from evoquant.research.registry import build_strategy, config_from, prepare_inputs, version
from evoquant.research.training import candidates
from evoquant.services.timing_experiment import DailyBar, replay_block


def test_confirmed_pivots_have_two_bar_delay():
    path = np.array([4, 5, 9, 6, 4, 2, 5, 7, 11, 8, 6, 4, 5, 6], float)
    direction = swing_direction(path + .2, path - .2)
    assert not direction[:-1].any()
    assert direction[-1] == 1
    assert not swing_direction(path[:-1]+.2, path[:-1]-.2).any()


def test_no_current_week_leak_and_gaps():
    days = [date(2024, 1, 1) + timedelta(days=i) for i in range(75) if i % 7 < 5]
    values = np.arange(len(days), dtype=float)+100
    original = weekly_direction(days, values)
    assert original[-1] == 1
    values[-5:] = 1
    np.testing.assert_array_equal(weekly_direction(days, values), original)
    assert weekly_direction(days + [days[-1]+timedelta(days=21)], np.r_[values, 120])[-1] == 0


def test_direction_on_flat_and_monotone_bars():
    for sign in [1, -1, 0]:
        c = 100. + sign*np.arange(65)
        assert adx_direction(c+1, c-1, c)[-1] == sign


def test_all_pattern_models_use_causal_inputs_and_same_execution():
    plan = json.loads((Path(__file__).parents[1]/'configs/strategies/patterns.json').read_bytes())
    configs = candidates(RegimeRules(confirm=7), plan)
    assert len(set(map(version, configs))) == 7
    with pytest.raises(ValueError):
        candidates(configs[0], [{'detector': 'bogus'}])
    days = [date(2024, 1, 1) + timedelta(days=i) for i in range(300) if i%7 < 5]
    group = {'A': {d: DailyBar(d, c, c+1, c-1, c, 1000 + i%4*200)
                   for i,d in enumerate(days) if i not in (82, 99)
                   for c in [90 + .25*i + np.sin(i/8)*10]}}
    market = dict(breadth=np.ones(len(days)), vix=np.full(len(days), 15.))
    x = prepare_inputs(days, group, market, configs)
    short = prepare_inputs(days[:152], group, market, configs)
    for cfg in configs:
        assert config_from(asdict(cfg)) == cfg
        long_model = build_strategy(x, cfg)
        short_model = build_strategy(short, cfg)
        np.testing.assert_array_equal(long_model.x['signals']['state'][:152],
                                      short_model.x['signals']['state'])
        block = replay_block(days, group, long_model.decide)
        reconcile(block, *simulate(x, cfg, .001, 100000.))
