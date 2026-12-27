"""日线存档和 NAS 调度隔离，固定提供方，不依赖公网。"""
from datetime import date
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from evoquant.api import create_app
from evoquant.storage import PostgreSQLStore


def test_scheduler_is_nas_only(monkeypatch):
    import evoquant.api as api
    threads = Mock()
    monkeypatch.setattr(api, 'threading', threads)
    monkeypatch.setenv('EVOQUANT_DAILY_POOL', '1')
    monkeypatch.delenv('EVOQUANT_SCHEDULER_OWNER', raising=False)
    with TestClient(create_app(store=object(), enable_auto_scheduler=True)):
        threads.Thread.assert_not_called()
    monkeypatch.setenv('EVOQUANT_SCHEDULER_OWNER', 'nas')
    with TestClient(create_app(store=object())):
        threads.Thread.assert_not_called()
    with TestClient(create_app(store=object(), enable_auto_scheduler=True)):
        names = [call.kwargs['name'] for call in threads.Thread.call_args_list]
        assert names.count('evoquant-check-US') == names.count('evoquant-history-US') == 1


def response(days):
    rows = [dict(date=d, open='$10', high='$11', low='$9', close='$10', volume='1,000') for d in days]
    return dict(symbol='ABC', totalRecords=len(rows), tradesTable=dict(rows=rows))


def test_rejects_partial_duplicate_and_wrong_identity():
    from evoquant.providers.nasdaq_history import parse_history
    data = response(['01/06/2026', '01/05/2026'])
    assert len(parse_history('ABC', data)) == 2
    for bad in [{**data, 'totalRecords': 2000}, {**data, 'symbol': 'NEW'},
                response(['01/05/2026'] * 2)]:
        with pytest.raises(ValueError):
            parse_history('ABC', bad)


def test_bounds_and_gaps_are_independent_of_raw_quotes():
    from evoquant.services.history_archive import select_window, decade
    from evoquant.providers.nasdaq_history import parse_history
    assert decade(date(2024, 2, 29)) == date(2014, 2, 28)
    bars = parse_history('ABC', response(['01/06/2026', '01/05/2026', '01/02/2026', '11/04/2025']))
    data = select_window(bars, date(2026, 1, 5), date(2026, 1, 6), {'2026-01-06': 10, '2026-01-05': 10})
    assert len(data.rows) == 2 and data.missing == 0
    data = select_window(bars, date(2025, 11, 4), date(2026, 1, 6), {'2026-01-06': 10})
    assert data.rows[0][0] == '2026-01-02' and data.missing > 0
    with pytest.raises(ValueError):
        select_window(bars, date(2026, 1, 5), date(2026, 1, 6), {'2026-01-06': 20})


def test_resume_and_shared_schedule_pause(monkeypatch):
    from threading import Event
    from evoquant.domain import Market
    from evoquant.providers.nasdaq_history import parse_history
    from evoquant.services import history_archive as worker
    from evoquant.services.scheduler import SchedulerService
    from evoquant.services.us_pool import Candidate, publish, decide
    from test_us_pool import DAY, NOW, pair
    store = PostgreSQLStore()
    item = Candidate('ABC', '样本', '234', 'A1', '2026-01-05')
    publish(store, DAY, 'final', [decide(item, DAY, pair('10'))], NOW)
    with store.connection() as conn:
        conn.execute("INSERT INTO us_history_state VALUES ('A1','ABC',?,'final','ok',1,'{}','')", (str(DAY),))
        conn.execute("""INSERT INTO us_prices VALUES ('A1',?,'ABC',9,11,8,10,9,11,8,10,100,1000,
                        'longbridge','')""", (str(DAY),))
    scheduler = SchedulerService(store)
    scheduler.set_enabled(Market.US, False)
    fetch = Mock(return_value=parse_history('ABC', response(['01/06/2026', '01/05/2026'])))
    monkeypatch.setattr(worker, 'fetch_history', fetch)
    monkeypatch.setenv('EVOQUANT_DAILY_POOL', '1')
    monkeypatch.setenv('EVOQUANT_SCHEDULER_OWNER', 'nas')
    event = Mock(spec=Event)
    event.wait.return_value = False
    worker.archive_batch(store, event)
    fetch.assert_not_called()
    scheduler.set_enabled(Market.US, True)
    monkeypatch.delenv('EVOQUANT_SCHEDULER_OWNER')
    worker.archive_batch(store, event)
    fetch.assert_not_called()
    monkeypatch.setenv('EVOQUANT_SCHEDULER_OWNER', 'nas')
    worker.archive_batch(store, event)
    worker.archive_batch(store, event)
    fetch.assert_called_once_with('ABC', date(2026, 1, 5), DAY)
    with store.connection() as conn:
        assert conn.execute("SELECT count(*) FROM us_archive_bars").fetchone()[0] == 2
        assert conn.execute("SELECT count(*) FROM us_prices").fetchone()[0] == 1
        assert conn.execute("SELECT state FROM us_archive_state").fetchone()[0] == 'ready'

    from evoquant.services.data_overview import DataOverviewService
    from evoquant.services.stock_pool import StockPoolService
    stats = DataOverviewService(store).overview()['archive']
    assert (stats['total'], stats['complete'], stats['decade'], stats['bars']) == (1, 1, 0, 2)
    rows = StockPoolService(store).dynamic_page(page=1, page_size=20, market=None, query='', view='members')
    row = rows['items'][0]
    assert row['archive_count'] == 2 and row['bar_count'] == 1

def test_local_direct_tick_does_not_schedule_or_scan(monkeypatch):
    import evoquant.services.daily_maintenance as daily
    from evoquant.domain import Market
    from test_us_pool import NOW
    store = PostgreSQLStore()
    run = Mock()
    monkeypatch.setattr(daily, '_run', run)
    monkeypatch.delenv('EVOQUANT_SCHEDULER_OWNER', raising=False)
    monkeypatch.setenv('EVOQUANT_DAILY_POOL', '1')
    daily.tick(store, Market.US, NOW)
    run.assert_not_called()
