from datetime import date
from dataclasses import replace
from evoquant.domain import Market
from evoquant.services.benchmarks import BenchmarkDataService
from evoquant.services.instruments import InstrumentMaster, InstrumentRecord
from evoquant.services.market_data import MarketDataService
from evoquant.storage import PostgreSQLStore
from test_market_data import FakeProvider, _bar


def test_refresh_copies_spy_to_benchmarks_and_preserves_non_pool_history():
    store = PostgreSQLStore()
    market = MarketDataService(store)
    day = date(2026, 1, 2)
    market.sync_bars(FakeProvider([_bar('SPY', day)]), ['SPY'], Market.US, day, day)
    master = InstrumentMaster(store)
    apple = InstrumentRecord('AAPL', Market.US, 'Apple', '', 'NASDAQ', 'USD', '', 'SP500', True, 1)
    master.replace_universe(Market.US, [apple])
    master.replace_universe(Market.US, [apple])
    assert master.list_by_market(Market.US)[0].symbol == 'AAPL'
    raw = market.list_bars(Market.US, ['SPY'], day, day)
    assert len(raw) == 1
    assert BenchmarkDataService(store).bars(Market.US, 'SPY') == raw


def test_incomplete_benchmark_replacement_keeps_old_history():
    service=BenchmarkDataService(PostgreSQLStore())
    assert service.sync(FakeProvider([_bar('SPY',date(2026,1,2))]),today=date(2026,1,2))
    assert not service.sync(FakeProvider([replace(_bar('SPY',date(2026,1,5)),source='other')]),today=date(2026,1,5))
    assert [row.source for row in service.bars(Market.US,'SPY')]==['fake']
