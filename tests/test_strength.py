import numpy as np
import pandas as pd
import pytest

from evoquant.services.research_panel import Panel, conditional_beta
from evoquant.services.strength import scores
from evoquant.services.robot_quality import diagnose, robot_state


def panel():
    moves = np.tile([.01, -.02, .02, -.01], 21)
    close = pd.DataFrame({s: np.cumprod(1 + moves * k + drift) * 100
                          for s, k, drift in [('FAST', 2, .006), ('SLOW', 1, .001)]})
    return Panel(close, close * 0 + 100000, pd.Series(np.cumprod(1 + moves)))


def test_portfolio_factor_scores_use_only_closed_windows_and_real_benchmark():
    p = panel()
    result = scores(p, 81)
    assert list(result.columns) == ['score']
    assert result['score'].to_dict() == pytest.approx({'FAST': 70., 'SLOW': 35.})
    p.close.iloc[82:] = 1
    pd.testing.assert_frame_equal(scores(p, 81), result)
    missing = panel()
    missing.close.iloc[81, 0] = np.nan
    assert list(scores(missing, 81).index) == ['SLOW']
    p.benchmark[:] = np.nan
    assert scores(p, 81)['score'].to_dict() == pytest.approx({'FAST': 67.5, 'SLOW': 37.5})


def test_insufficient_or_constant_benchmark_is_not_zero_beta():
    assert np.isnan(conditional_beta(np.ones(30), np.ones((30, 1)), True)[0])


def test_robot_separates_triggers_forced_points_and_fills():
    candles = [[str(i), v, v, v, v] for i, v in enumerate(range(100, 120))]
    points = [dict(session='1', kind='fill', target_weight=1, price=101),
              dict(session='5', kind='fill', target_weight=0, price=105),
              dict(session='7', kind='fill', target_weight=.5, price=107),
              dict(session='19', kind='trigger', target_weight=0, price=119)]
    assert robot_state(points, '19') == '退出'
    assert robot_state(points, '18') == '持有'
    q = diagnose(candles, points)
    assert q['exits'] == 1 and q['missed'] == 1
    assert q['entries'] == 2 and q['reentries'] == 1
    assert q['recaptured'] == 1
    assert q['giveback'] == 0
    points[1]['forced'] = True
    assert diagnose(candles, points)['exits'] == 0


def test_liquidity_and_turnover_do_not_use_future():
    p = panel()
    p.volume.iloc[-15:, 0] = 1
    assert scores(p, 65).index[0] == 'FAST'
    assert list(scores(p, 83).index) == ['SLOW']


def test_cn_index_is_not_treated_as_shenzhen_stock():
    from datetime import date
    from types import SimpleNamespace
    from unittest.mock import patch
    from evoquant.domain import Market
    from evoquant.providers.baostock import BaostockProvider
    from evoquant.providers.yahoo import YahooFinanceProvider

    day = date(2026, 12, 18)
    args = (['000300.SH'], Market.CN, day, day)
    with patch('baostock.login', return_value=SimpleNamespace(error_code='0')), \
            patch('baostock.logout'), patch('baostock.query_history_k_data_plus') as query:
        query.return_value.error_code = '0'
        query.return_value.get_data.return_value = pd.DataFrame()
        BaostockProvider()._sync_bars_direct(*args)
        assert query.call_args.kwargs['code'] == 'sh.000300'
    with patch('yfinance.download', return_value=pd.DataFrame()) as fetch:
        YahooFinanceProvider().sync_bars(*args)
        assert fetch.call_args.kwargs['tickers'] == '000300.SS'
