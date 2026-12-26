"""四状态模型只依赖已完成日线和实际成交的仓位。"""
from datetime import date, timedelta

import numpy as np
import pytest

from evoquant.research.evaluation import reconcile, simulate
from evoquant.research.features import market_inputs
from evoquant.research.regimes import DOWN, RANGE, TURN, UP, RegimeRules, RegimeStrategy
from evoquant.research.registry import prepare_inputs, version
from evoquant.research.robot import Rules
from evoquant.research.training import candidates
from evoquant.services.timing_experiment import DailyBar, replay_block


def inputs():
    shape = (20, 4)
    signals = {key: np.zeros(shape, bool) for key in
               ('entry', 'pulse', 'spring', 'add', 'box_fail', 'box_exit', 'retest', 'bounce', 'below10', 'snapback', 'center_hit', 'lower_fail')}
    signals['atr'] = np.full(shape, 2.)
    signals['state'] = np.tile([UP, DOWN, TURN, RANGE], (20, 1))
    return dict(symbols=list('ABCD'), live=np.ones(shape, bool), open=np.full(shape, 100.),
                close=np.full(shape, 100.), signals=signals,
                market=dict(breadth=np.ones(20), vix=np.full(20, 15.)))


def test_independent_branches_and_sell_priority():
    x = inputs()
    f = x['signals']
    f['pulse'][0] = f['spring'][0] = f['bounce'][0] = True
    model = RegimeStrategy(x, RegimeRules())
    act, weight = model.plan(0, np.zeros(4))
    assert list(weight) == [1., 0., .3, .5]
    assert act[1] == 0
    f['state'][1, 2:] = UP
    f['add'][1] = True
    f['box_exit'][1, 3] = True
    act, weight = model.plan(1, weight)
    assert weight[2] == 1 and act[3] != 0 and weight[3] == 0
    f['below10'][2, 2] = True
    act, _ = model.plan(2, np.array([1., 0., 1., 0.]))
    assert act[2] == 0


def test_down_confirmation_and_stress_allow_sales():
    x = inputs()
    x['signals']['state'][:3] = DOWN
    x['market']['vix'][:] = 28
    model = RegimeStrategy(x, RegimeRules())
    for day in range(3):
        act, weight = model.plan(day, np.ones(4))
        assert np.all(act != 0) if day == 2 else np.all(act == 0)
        assert not weight.any()
    x['signals']['entry'][3] = x['signals']['spring'][3] = x['signals']['bounce'][3] = True
    assert not model.plan(3, np.zeros(4))[0].any()


def test_trial_timeout_and_cancelled_order():
    x = inputs()
    x['signals']['bounce'][0, 2] = True
    model = RegimeStrategy(x, RegimeRules())
    model.plan(0, np.zeros(4))
    x['live'][1, 2] = False
    model.plan(1, np.zeros(4))
    assert not model.plan(2, np.zeros(4))[0].any()
    x['signals']['bounce'][3, 2] = True
    _, holding = model.plan(3, np.zeros(4))
    for day in range(4, 14):
        act, _ = model.plan(day, holding)
        assert bool(act[2]) == (day == 13)


def test_models_are_distinct_and_frozen():
    parent, first, second = candidates(Rules(), [{'policy': 'four_states'},
                                                   {'policy': 'four_states', 'confirm': 1}])
    assert first == RegimeRules()
    assert len({version(parent), version(first), version(second)}) == 3
    for item in [{'policy': 'invalid'}, {'policy': 'four_states', 'wait': 5},
                 {'policy': 'four_states', 'confirm': 0}, {'policy': 'four_states', 'initial': 1}]:
        with pytest.raises(ValueError):
            candidates(parent, [item])


def test_prefix_and_replay_parity_with_missing_session():
    days = [date(2023, 1, 1) + timedelta(days=i) for i in range(240)]
    cfg = RegimeRules()
    bars = {'A': {d: DailyBar(d, c, c + 1, c - 1, c, 1000 + i % 4 * 200)
                  for i, d in enumerate(days) if i not in (61, 137)
                  for c in [100 + .1*i + 13*np.sin(i/8)]}}
    vix = {days[0]-timedelta(days=1): 10., **dict.fromkeys(days, 15.)}

    def replay(window):
        x = prepare_inputs(window, bars, market_inputs(window, bars, vix), [cfg])
        block = replay_block(window, bars, RegimeStrategy(x, cfg).decide)
        reconcile(block, *simulate(x, cfg, .001, 100000.))
        return [p for p in block['symbols']['A']['points'] if not p['forced']]

    short = replay(days[:155])
    assert short and short == [p for p in replay(days) if p['session'] <= days[154].isoformat()]


def test_oversold_requires_reclaim_and_only_trades_when_enabled():
    x = inputs()
    f = x['signals']
    f['state'][:] = DOWN
    f['snapback'][0] = True
    assert not RegimeStrategy(x, RegimeRules()).plan(0, np.zeros(4))[0].any()
    model = RegimeStrategy(x, RegimeRules(oversold=True, confirm=1))
    _, weight = model.plan(0, np.zeros(4))
    assert np.all(weight == .15)
    f['center_hit'][1, 0] = f['lower_fail'][1, 1] = True
    x['close'][1, 2] = 96.
    act, target = model.plan(1, weight)
    assert list(act != 0) == [True, True, True, False]
    assert not target.any()
    for day in range(2, 6):
        act, _ = model.plan(day, np.array([0., 0., 0., .15]))
        assert bool(act[3]) == (day == 5)
    x['market']['vix'][0] = 28.
    assert not RegimeStrategy(x, RegimeRules(oversold=True)).plan(0, np.zeros(4))[0].any()


def test_prior_rsi_and_descending_channel():
    from evoquant.research.regimes import channel_signals, prior_rsi
    c = np.r_[np.arange(150., 130., -1.), 128., 128.35]
    assert prior_rsi(c)[-1] == 0.
    assert prior_rsi(np.ones(30))[-1] == 50.
    assert prior_rsi(np.arange(30.))[-1] == 100.
    low = c - .1
    low[-1] = 125
    atr = np.ones(len(c)) * 2
    signals = channel_signals(c, low, atr)
    assert signals['snapback'][-1]
    low[-1] = 128.2
    assert not channel_signals(c, low, atr)['snapback'][-1]


def test_trend_confirmation_and_uncertain_days():
    from evoquant.research.regimes import classify
    up = np.array([0, 3, 3, 2, 1, 0, 0, 0])
    down = np.array([0, 0, 0, 0, 0, 3, 3, 3])
    turn = np.array([False] * 7 + [True])
    box = np.array([True] + [False] * 7)
    assert list(classify(up, down, turn, box)) == [RANGE, 0, UP, UP, 0, 0, DOWN, TURN]


def test_unknown_prohibits_buys_but_retains_stop():
    x = inputs()
    x['signals']['state'][1] = 0
    x['signals']['entry'][:] = True
    x['signals']['spring'][1] = True
    model = RegimeStrategy(x, RegimeRules())
    _, weight = model.plan(0, np.zeros(4))
    x['close'][1, 0] = 82
    act, target = model.plan(1, weight)
    assert act[0] != 0 and not target.any() and not act[1:].any()


def test_diagnostics_count_first_day_and_exclude_unfinished_windows():
    from evoquant.research.regime_diagnostics import describe
    days = list(range(40))
    bars = {'A': {d: DailyBar(d, 100+d, 101+d, 99+d, 100+d, 1000.) for d in days}}
    states = np.array([0]*20 + [TURN]*2 + [UP]*12 + [DOWN]*6)
    x = dict(days=days, symbols=['A'], close=(np.arange(40)+100)[:, None],
             live=np.ones((40, 1), bool), signals={'state': states[:, None]})
    result = describe(x, bars, 'state')
    assert result['coverage'] == 1 and result['turn_to_up'] == 1
    assert result['switches'] == pytest.approx(2/19)
    assert result['states']['上行']['samples'] == 1
    assert result['states']['上行']['median_days'] == 12
    assert result['states']['下行']['samples'] == 0
    assert result['states']['下行']['success'] is None


def test_feature_prefix_including_state_and_rsi_is_unchanged():
    days = [date(2025, 1, 1) + timedelta(days=i) for i in range(150)]
    bars = {'A': {d: DailyBar(d, c, c+1, c-1, c, 100.)
                  for i, d in enumerate(days) if i != 86
                  for c in [80 + np.sin(i/7)*12 + i*.08]}}
    short = prepare_inputs(days[:100], bars, {}, [RegimeRules()])
    full = prepare_inputs(days, bars, {}, [RegimeRules()])
    for name, data in short['signals'].items():
        np.testing.assert_array_equal(data, full['signals'][name][:100])
