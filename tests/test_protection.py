"""检验市场宽度的因果性、保护动作和入选约束。"""
from datetime import date, timedelta

import numpy as np
import pytest

from evoquant.research.protection import Guard, Protection, breadth, assess
from evoquant.services.timing_experiment import DailyBar


def test_guard_breadth_excludes_gaps_and_future_bars():
    days = [date(2020, 1, 1)+timedelta(days=i) for i in range(15)]
    bars = {'A': {day: DailyBar(day, c, c+1, c-1, c, 1000.) for i, day in enumerate(days)
                  for c in [100.+i] if i != 8}}
    values = breadth(days, bars, {'m5', 'd3'})
    assert values['m5'][5] == 1 and np.isnan(values['m5'][13]) and values['m5'][14] == 1
    assert np.isnan(values['d3'][11]) and values['d3'][12] == 1
    short = breadth(days[:10], bars, {'m5'})
    np.testing.assert_equal(values['m5'][:10], short['m5'])


def test_guard_profit_exit_and_cooldown():
    c = np.array([[100.], [100.], [110.], [105.], [105.]])
    x = dict(symbols=['A'], live=np.isfinite(c), close=c, open=c, turnover20=c,
             signals={'atr': np.full_like(c, 2.)}, market={'vix':np.full(5, 18.),
             'guard':{'m100':np.full(5, .35)}})
    robot = Protection(x, Guard(arm=4, trail=2, cooldown=3))
    acts = [robot.plan(i, np.array([w]))[0][0] for i,w in enumerate([0,1,1,1,0])]
    assert acts == [1,0,0,5,0]


def test_equal_exposure_is_a_requirement_and_participation_is_not_a_bonus():
    row = dict(eligible=True, score=63., score_components=dict(timing=12., direction=8.),
               mean_strategy_return=.9, timing_excess=-.01)
    assert not assess(row,.7,.4)['passed']
    row['timing_excess'] = .01
    assert assess(row,.7,.4)['passed']
    assert assess(row,.2,.7)['adjusted'] == pytest.approx(53.)
    assert not assess(row,.7,.03)['passed']
    assert not assess(row,None,.6)['passed']


def test_opportunity_and_actual_hit_rates_distinguish_direction_and_gaps():
    from evoquant.research.protection import opportunities, participation, fill_accuracy

    c = np.r_[np.full(20, 100.), np.arange(102., 126., 2), np.arange(122., 82., -2)]
    days = [date(2021, 1, 1)+timedelta(days=i) for i in range(len(c))]
    x = dict(days=days, close=c[:,None], signals={'atr':np.ones((len(c),1))},
             spans=[[(0,len(c))]])
    w = opportunities(x)
    equity = np.r_[100.,c][:,None]
    assert participation(w,equity) == pytest.approx((1.,0.))
    assert participation(w,np.full_like(equity,100.)) == pytest.approx((0.,1.))
    orders = [[dict(session=days[i].isoformat(), target_weight=t, price=c[i]-2*t, forced=False)
               for i,t in [(20,1),(32,0)]]]
    orders[0][1]['price'] += 2
    assert fill_accuracy(x,orders,.001)['buy']['hit'] == 1
    assert fill_accuracy(x,orders,.001)['sell']['hit'] == 1
    import json
    from evoquant.research.inputs import fingerprint
    accuracy = fill_accuracy(x, orders, .001)
    assert fingerprint(accuracy) == fingerprint(json.loads(json.dumps(accuracy)))
    x['spans'] = [[(0,25),(26,len(c))]]
    assert fill_accuracy(x,orders,.001)['buy']['count'] == 0


def test_selection_checks_stops_accuracy_and_excess():
    from dataclasses import asdict
    from evoquant.research.protection_study import select

    def case(i, score, stop, excess, hit):
        return dict(round=i, passed=excess > 0, adjusted=score,
                    parameters=asdict(Guard(stop=stop, arm=4, trail=3, liquid=1e6)),
                    accuracy={'buy': {'hit':.56}, 'sell': {'hit': hit}})
    rows = [case(1, 67, 0, 1., .6), case(2, 65, 5, -.1, .59),
            case(3, 64, 5, 1., .46), case(4, 62, 5, 1., .51)]
    assert select(rows)['round'] == 4
    with pytest.raises(ValueError):
        select(rows[:-1])
