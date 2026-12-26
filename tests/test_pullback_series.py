"""检查回踩模型的因果性、缺口、成本和账户一致性。"""
from dataclasses import asdict
from datetime import date, timedelta

import numpy as np
import pytest

from evoquant.research.evaluation import reconcile, simulate
from evoquant.research.registry import build_strategy, config_from, prepare_inputs, version
from evoquant.research.robot import Rules
from evoquant.research.training import candidates
from evoquant.services.timing_experiment import DailyBar, replay_block


def test_pullback_series_trades_use_past_only_and_reconcile():
    cfg = candidates(Rules(), [{'policy':'pullback', 'depth':.5, 'hold':8}])[1]
    assert config_from(asdict(cfg)) == cfg
    assert version(cfg) != version(Rules())
    days = [date(2020,1,1)+timedelta(days=i) for i in range(320)]
    bars = {'A': {d: DailyBar(d, v, v+1, v-1, v, 100000.) for i,d in enumerate(days)
                  for v in [100.+.12*i+7*np.sin(i/4)] if i!=167}}
    market = dict(breadth=np.full(len(days), .55), vix=np.full(len(days), 14.), split_gaps=True)
    x = prepare_inputs(days, bars, market, [cfg])
    short = prepare_inputs(days[:215], bars, market, [cfg])
    for key, values in x['pullback'].items():
        np.testing.assert_array_equal(values[:215], short['pullback'][key])
    block = replay_block(days, bars, build_strategy(x,cfg).decide, split_gaps=True)
    assert len(block['symbols']['A']['points']) >= 4
    reconcile(block, *simulate(x,cfg,.001,100000.))
    market['vix'][:] = 90
    assert simulate(x,cfg,.001,100000.)[1] == [[]]
    for key, value in [('depth', float('nan')), ('hold', 0), ('weight', 1.1), ('stop', -1)]:
        with pytest.raises(ValueError):
            candidates(Rules(), [{'policy':'pullback', key:value}])


def test_pullback_plan_contains_ten_distinct_batches():
    import json
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / 'configs/strategies/pullback-100.json'
    configs = candidates(Rules(), json.loads(path.read_bytes()))[1:]
    assert len(configs) == len(set(configs)) == 100
    assert all(cfg.policy == 'pullback' and config_from(asdict(cfg)) == cfg for cfg in configs)
    assert candidates(configs[0], [{'stop': 3.5}])[1].depth == configs[0].depth
    with pytest.raises(ValueError):
        candidates(configs[0], [{'unknown': 1}])
