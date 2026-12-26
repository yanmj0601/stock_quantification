from datetime import date

from evoquant.routes.schemas import BarSyncJobCreate
from evoquant.domain import Market
from evoquant.services.data_overview import DataOverviewService
from evoquant.services.instruments import InstrumentMaster, InstrumentRecord
from evoquant.services.market_data import MarketDataService
from evoquant.storage import PostgreSQLStore


def test_manual_updates_default_to_incremental():
    assert BarSyncJobCreate().mode == 'incremental'


def test_overview_uses_tradable_universe_and_hides_old_tasks():
    from evoquant.services.bar_sync import BarSyncJobService
    from test_bar_sync_jobs import RecordingProvider
    store = PostgreSQLStore()
    InstrumentMaster(store).upsert_many([
        InstrumentRecord(symbol, Market.US, symbol, '', '', 'USD', '', '', active, 1)
        for symbol, active in [('AAA', True), ('BBB', True), ('BLOCKED', False)]])
    MarketDataService(store).sync_bars(RecordingProvider(), ['AAA', 'BLOCKED'], Market.US, date(2026, 1, 1), date(2026, 1, 2))
    job = BarSyncJobService(store).create_job(Market.US, mode='incremental')
    data = DataOverviewService(store).overview()
    us = next(row for row in data['markets'] if row['market'] == 'US')
    assert us['total_symbols'] == 2
    assert us['covered_symbols'] == 1
    assert us['coverage'] == .5
    assert us['history_250_symbols'] == 0
    assert us['latest_session'] == '2026-01-02'
    assert us['active_job']['id'] == job.id
    with store.connection() as conn:
        conn.execute('UPDATE bar_sync_jobs SET updated_at=? WHERE id=?', ('2020-01-01T00:00:00+00:00', job.id))
    assert next(row for row in DataOverviewService(store).overview()['markets'] if row['market'] == 'US')['active_job'] is None
    BarSyncJobService(store).run_job(job.id, RecordingProvider(), today=date(2026, 1, 3))
    assert next(row for row in DataOverviewService(store).overview()['markets'] if row['market'] == 'US')['active_job'] is None


def test_overview_completeness_adjusts_new_listing_and_excludes_inactive(monkeypatch):
    from evoquant.domain import utc_now
    from test_bar_sync_jobs import RecordingProvider
    monkeypatch.setattr('evoquant.services.data_overview.market_sessions',
                        lambda market, start, now: [date(2026, 1, 5), date(2026, 1, 6)])
    store = PostgreSQLStore()
    InstrumentMaster(store).upsert_many([
        InstrumentRecord(symbol, Market.US, symbol, '', '', 'USD', '', '', active, 1)
        for symbol, active in [('OLD', True), ('NEW', True), ('UNKNOWN', True), ('BLOCKED', False)]])
    service = MarketDataService(store)
    service.sync_bars(RecordingProvider(), ['OLD'], Market.US, date(2026,1,5), date(2026,1,5))
    service.sync_bars(RecordingProvider(), ['NEW', 'UNKNOWN', 'BLOCKED'], Market.US, date(2026,1,6), date(2026,1,6))
    with store.connection() as conn:
        conn.executemany('INSERT INTO instrument_listing_dates(market,symbol,listing_date,source,checked_at) VALUES (?,?,?,?,?)',
                         [('US', s, d, 'test', utc_now().isoformat()) for s, d in
                          [('OLD','2020-01-01'), ('NEW','2026-01-06'), ('BLOCKED','2020-01-01')]])
    result = next(r for r in DataOverviewService(store).overview()['markets'] if r['market'] == 'US')['completeness']
    assert result['assessed_symbols'] == 2
    assert result['unknown_listing_symbols'] == 1
    assert [t['symbols'] for t in result['thresholds']] == [1, 1, 1]
    assert result['thresholds'][0]['ratio'] == 1/3


def test_expired_overview_serves_previous_statistics_during_refresh(monkeypatch):
    from contextlib import contextmanager
    from threading import Event
    from unittest.mock import Mock

    started = Event()
    finish = Event()
    updated = Event()
    conn = Mock()
    conn.execute.return_value.fetchall.return_value = []

    @contextmanager
    def connection():
        yield conn

    monkeypatch.setattr('evoquant.services.task_runs.TaskRunService._recover', lambda *args: None)
    store = Mock()
    store.connection = connection
    service = DataOverviewService(store)
    service._cache = (0, {'dataset_count': 1, 'markets': []})
    original_refresh = service._refresh_background

    def statistics(now):
        started.set()
        assert finish.wait(5)
        return {'dataset_count': 2, 'markets': []}

    def refresh(now):
        original_refresh(now)
        updated.set()

    monkeypatch.setattr(service, '_statistics', statistics)
    monkeypatch.setattr(service, '_refresh_background', refresh)
    try:
        assert service.overview()['dataset_count'] == 1
        assert started.wait(5)
        assert service.overview()['dataset_count'] == 1
    finally:
        finish.set()
    assert updated.wait(5)
    assert service.overview()['dataset_count'] == 2
