"""验证 V5 的方向、成交权重和独立样本门槛。"""
from datetime import date, timedelta

import numpy as np
import pytest

from evoquant.research.evaluation import evaluate
from evoquant.services.timing_diagnostics import HORIZONS


def sample(events, path=None, spans=None, copies=1):
    days = [date(2020, 1, 1)+timedelta(days=i) for i in range(300)]
    candles = [[d.isoformat(), 100., 101., 99., 100.] for d in days]
    for i, price in (path or {}).items():
        candles[i][4] = price
        candles[i][2] = max(101., price)
        candles[i][3] = min(99., price)
    marks = [dict(session=days[i].isoformat(), kind='fill', price=100., forced=forced,
                  target_weight=w, fee=0.) for i, w, forced in events]
    flat = np.ones((301, copies))
    return evaluate(flat, [marks]*copies, [candles]*copies, [spans]*copies if spans else None,
                    dict(hold=flat, days=days, etfs={}, fee=0.))


def test_buy_and_sell_weight_actual_trading_days():
    assert tuple(HORIZONS) == (1, 3, 5, 10)
    events = [(20, 1., False), (60, 0., False), (100, 1., False), (140, 0., False)]
    for offset, weight in [(0, .1), (2, .3), (4, .4), (9, .2)]:
        good = sample(events, {20+offset:102., 60+offset:98., 100+offset:102., 140+offset:98.})
        bad = sample(events, {20+offset:98., 60+offset:102., 100+offset:98., 140+offset:102.})
        for key in ('buy', 'sell'):
            assert good['point_quality'][key]['weighted_atr'] == pytest.approx(weight)
            assert bad['point_quality'][key]['weighted_atr'] == pytest.approx(-weight)
        assert good['score'] > bad['score']


def test_duplicate_exit_day_cannot_qualify_or_inflate_confidence():
    events = [(20, 1., False), (60, 0., False), (90, 1., False), (299, 0., True)]
    a = sample(events)
    b = sample(events, copies=50)
    assert not a['eligible'] and not b['eligible']
    assert b['score'] == -2
    assert a['confidence']['sell_days'] == b['confidence']['sell_days'] == 1


def test_gaps_truncate_outcomes_and_additions_use_incremental_weight():
    events = [(20, .25, False), (40, 1., False), (60, 0., False)]
    r = sample(events, {20:102., 40:98., 65:80.}, [(0, 63), (64, 301)])
    assert r['point_quality']['buy']['horizons']['1']['mean_atr'] == pytest.approx(-.5)
    assert r['point_quality']['sell']['horizons']['5']['count'] == 0
    assert r['point_quality']['sell']['horizons']['3']['count'] == 1
    assert set(r['score_components']) == {'buy','sell','timing','direction','breadth','risk','efficiency'}
