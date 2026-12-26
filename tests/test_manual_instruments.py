"""手动个股和指数身份独立，测试只使用固定行情。"""
from datetime import date, timedelta

import pytest

from evoquant.api import create_app
from evoquant.domain import Market
from evoquant.providers.base import ProviderBar
from evoquant.services.instruments import InstrumentMaster, InstrumentRecord
from evoquant.services.market_data import MarketDataService
from evoquant.services.manual_instruments import ManualInstrumentService, normalize_symbol
from evoquant.services.stock_pool import StockPoolService
from evoquant.storage import PostgreSQLStore
from test_api import TestClient


class ManualProvider:
    name = 'manual-test'

    def __init__(self, empty=False):
        self.calls = []
        self.empty = empty

    def sync_bars(self, symbols, market, start, end, timeframe='1d'):
        self.calls.append((symbols, market, start, end))
        return [] if self.empty else [ProviderBar(symbol, market, end, 10, 11, 9, 10,
            100, 1000, True, False, False, False, self.name) for symbol in symbols]


def index(symbol='INDEX'):
    return InstrumentRecord(symbol, Market.US, symbol, '', 'NYSE', 'USD', '', 'SP500', True, 1)


def test_manual_survives_refresh_and_delete_keeps_history():
    store = PostgreSQLStore()
    service = ManualInstrumentService(store)
    day = date(2026, 1, 5)
    service.add(Market.US, ' own ', ManualProvider(), name='关注股票', today=day)
    master = InstrumentMaster(store)
    master.replace_universe(Market.US, [index()])
    page = StockPoolService(store).page(page=1, page_size=50, market=Market.US, query='', manual_only=True)
    assert [(r['symbol'], r['is_manual']) for r in page['items']] == [('OWN', True)]
    service.remove(Market.US, 'OWN')
    assert not any(r.tradable and r.symbol == 'OWN' for r in master.list_by_market(Market.US))
    master.replace_universe(Market.US, [index()])
    assert MarketDataService(store).latest_session(Market.US, ['OWN']) == day
    service.add(Market.US, 'OWN', ManualProvider())
    assert StockPoolService(store).page(page=1, page_size=50, market=Market.US, query='', manual_only=True)['total'] == 1


def test_overlap_duplicate_and_index_removal():
    store = PostgreSQLStore()
    master = InstrumentMaster(store)
    master.upsert_many([index('OWN')])
    service = ManualInstrumentService(store)
    provider = ManualProvider()
    assert not service.add(Market.US, 'OWN', provider)['already_added']
    assert service.add(Market.US, 'own', provider)['already_added']
    assert not provider.calls
    page = StockPoolService(store).page(page=1, page_size=50, market=Market.US,
                                        query='OWN', manual_only=True)
    assert page['total'] == 1 and page['items'][0]['index_membership'] == 'SP500'
    assert page['items'][0]['is_manual']
    service.remove(Market.US, 'OWN')
    assert master.list_by_market(Market.US)[0].tradable
    service.add(Market.US, 'OWN', provider)
    master.replace_universe(Market.US, [index()])
    own = next(r for r in master.list_by_market(Market.US) if r.symbol == 'OWN')
    assert own.tradable and own.index_membership == ''
    service.remove(Market.US, 'OWN')
    assert 'OWN' not in {row.symbol for row in master.list_by_market(Market.US)}
    rows = master.list_by_market(Market.US, include_inactive=True)
    assert not next(r for r in rows if r.symbol == 'OWN').tradable


def test_empty_provider_does_not_add_stock():
    store = PostgreSQLStore()
    with pytest.raises(ValueError, match='行情'):
        ManualInstrumentService(store).add(Market.US, 'BAD', ManualProvider(empty=True))
    assert InstrumentMaster(store).list_by_market(Market.US) == []


@pytest.mark.parametrize('market,raw,expected', [(Market.US, 'brk.b', 'BRK-B'), (Market.CN, '000001', '000001')])
def test_normalize_stock_code(market, raw, expected):
    assert normalize_symbol(market, raw) == expected


@pytest.mark.parametrize('market,raw', [(Market.US, 'A/B'), (Market.US, ''), (Market.CN, '1'), (Market.CN, '900001'), (Market.CRYPTO, 'BTC')])
def test_invalid_stock_code(market, raw):
    with pytest.raises(ValueError):
        normalize_symbol(market, raw)


def test_api_add_filter_delete_and_errors():
    store = PostgreSQLStore()
    provider = ManualProvider()
    client = TestClient(create_app(store=store, provider_factory=lambda _: provider))
    response = client.post('/api/instruments/manual', json={'market': 'US', 'symbol': 'own', 'name': '自选'})
    assert response.status_code == 201, response.text
    assert client.get('/api/instruments/page?manual_only=true').json()['items'][0]['is_manual']
    assert client.delete('/api/instruments/manual/US/OWN').status_code == 204
    assert client.get('/api/instruments/page').json()['total'] == 0
    assert client.delete('/api/instruments/manual/US/OWN').status_code == 404
    assert client.post('/api/instruments/manual', json={'market': 'US', 'symbol': 'A/B'}).status_code == 400


def test_manual_stock_is_in_daily_incremental_job(monkeypatch):
    from datetime import datetime, timezone
    from evoquant.services.auto_sync import AutoBarSyncService
    from evoquant.services.scheduler import SchedulerService
    store = PostgreSQLStore()
    provider = ManualProvider()
    today = date(2026, 10, 15)
    ManualInstrumentService(store).add(Market.US, 'OWN', provider, today=today)
    SchedulerService(store).set_enabled(Market.US, True)
    jobs = AutoBarSyncService(store, lambda _: provider).run_due_once(now=datetime(2026, 10, 16, 23, tzinfo=timezone.utc))
    assert any(j.market is Market.US and j.success_symbols == 1 for j in jobs)
    assert provider.calls[-1][2] == today + timedelta(days=1)


def test_provider_error_leaves_pool_unchanged():
    class BrokenProvider(ManualProvider):
        def sync_bars(self, *args, **kwargs):
            raise TimeoutError('provider failed')
    store = PostgreSQLStore()
    with pytest.raises(RuntimeError, match='稍后重试'):
        ManualInstrumentService(store).add(Market.US, 'OWN', BrokenProvider())
    assert InstrumentMaster(store).list_by_market(Market.US) == []


def test_cn_manual_and_deleted_stock_not_in_new_jobs():
    from evoquant.services.bar_sync import BarSyncJobService
    store = PostgreSQLStore()
    service = ManualInstrumentService(store)
    service.add(Market.CN, '000001', ManualProvider())
    row = InstrumentMaster(store).list_by_market(Market.CN)[0]
    assert row.symbol == '000001' and row.lot_size == 100 and row.currency == 'CNY'
    assert BarSyncJobService(store).create_job(Market.CN, mode='incremental').total_symbols == 1
    service.remove(Market.CN, '000001')
    with pytest.raises(ValueError, match='no instruments'):
        BarSyncJobService(store).create_job(Market.CN, mode='incremental')


def test_manual_routes_require_login():
    from fastapi.testclient import TestClient as AnonymousClient
    client = AnonymousClient(create_app(store=PostgreSQLStore()))
    assert client.post('/api/instruments/manual', json={'market': 'US', 'symbol': 'OWN'}).status_code == 401
    assert client.delete('/api/instruments/manual/US/OWN').status_code == 401
