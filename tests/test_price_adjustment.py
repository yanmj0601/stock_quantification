"""复权衔接和公司行动重取的回归测试。"""
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from evoquant.domain import Market
from evoquant.providers.base import PriceAdjustment, ProviderBar
from evoquant.services.market_data import MarketDataService
from evoquant.services.price_adjustments import overlap_scale


def test_overlap_scale_requires_stable_overlap():
    rows = {str(day): SimpleNamespace(close=100 + day) for day in range(5)}
    cached = {day: bar.close * 1.02 for day, bar in rows.items()}
    assert overlap_scale(rows, cached, set()) == pytest.approx(1.02)
    assert overlap_scale(rows, cached, {'0'}) is None
    cached['0'] *= 1.01
    assert overlap_scale(rows, cached, set()) is None


def test_cash_dividend_refresh_requires_complete_cached_history():
    day = date(2026, 1, 6)
    previous = day - timedelta(days=1)
    bar = ProviderBar('AAA', Market.US, day, 98, 99, 97, 98, 100, 9800,
                      True, False, False, False, 'tiingo',
                      PriceAdjustment((98, 99, 97, 98), 1, cash_dividend=2))
    previous_bar = replace(bar, session=previous, adjustment=PriceAdjustment((100, 101, 99, 100), .98))
    conn = Mock()
    conn.execute.return_value.fetchall.return_value = [
        {'symbol': 'AAA', 'session': previous.isoformat(), 'source': 'tiingo'},
    ]

    @contextmanager
    def connection():
        yield conn

    service = MarketDataService(SimpleNamespace(connection=connection))
    provider = SimpleNamespace(sync_bars=Mock(return_value=[bar]))
    assert service._consistent_sources(provider, [bar], ['AAA'], Market.US, day, '1d') == []
    provider.sync_bars.return_value = [previous_bar, bar]
    assert service._consistent_sources(provider, [bar], ['AAA'], Market.US, day, '1d') == [previous_bar, bar]


def test_longbridge_refreshes_new_bars_but_preserves_a_cache_only_result():
    from evoquant.services.market_data import _provider_to_market_bar

    day = date(2026, 1, 6)
    previous = day - timedelta(days=1)
    bar = ProviderBar('AAA', Market.US, day, 50, 51, 49, 50, 100, 5000,
                      True, False, False, False, 'longbridge')
    refreshed = replace(bar, session=previous, close=49)
    cached = _provider_to_market_bar(replace(refreshed, close=50))
    conn = Mock()
    conn.execute.return_value.fetchall.return_value = [
        {'symbol': 'AAA', 'session': previous.isoformat(), 'source': 'longbridge'},
    ]

    @contextmanager
    def connection():
        yield conn

    service = MarketDataService(SimpleNamespace(connection=connection))
    provider = SimpleNamespace(refetch_selected=Mock(return_value=[refreshed, bar]))
    assert service._consistent_sources(provider, [cached], ['AAA'], Market.US, previous, '1d') == [cached]
    provider.refetch_selected.assert_not_called()
    assert service._consistent_sources(provider, [bar], ['AAA'], Market.US, day, '1d') == [refreshed, bar]
    provider.refetch_selected.assert_called_once_with('AAA', Market.US, previous, day, '1d')
