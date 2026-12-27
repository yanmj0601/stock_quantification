"""全目录判定，公布时间和补历史都能离线重放。"""
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from evoquant.services.us_pool import Candidate, decide, publish, effective_date
from evoquant.storage import PostgreSQLStore

DAY = date(2026, 1, 6)
NOW = datetime(2026, 1, 6, 22, tzinfo=timezone.utc)
ITEM = Candidate('IPO', '测试', '123', 'S1', '2026-01-05')


def pair(price='2', cap='1000000000', **overrides):
    return ({'last_done': price, 'trade_status': 0, 'timestamp': str(int(NOW.timestamp()) - 3600),
             **overrides}, {'last_done': price, 'total_market_value': cap})


def test_no_rounding_or_hysteresis_and_hold():
    for quote, expected in [(pair(), True), (pair('1.9999'), False), (pair(cap='999999999.99'), False)]:
        assert decide(ITEM, DAY, quote).qualifies is expected
    for quote in [pair(timestamp=0), pair(cap=''), pair(cap='NaN'), pair(trade_status=2), ({}, {})]:
        assert decide(ITEM, DAY, quote).reason
    assert effective_date(DAY, NOW) == date(2026, 1, 7)
    assert effective_date(DAY, datetime(2026, 1, 7, 16, tzinfo=timezone.utc)) == date(2026, 1, 8)


def test_updates_hold_reentry_and_idempotence():
    store = PostgreSQLStore()
    def run(n, quote, candidate=ITEM):
        day, now = DAY.replace(day=n), NOW.replace(day=n)
        quote[0]['timestamp'] = str(int(now.timestamp()) - 3600)
        return publish(store, day, 'final', [decide(candidate, day, quote)], now)
    first = run(6, pair())
    assert first == run(6, pair('1'))
    assert first['members'] == 1
    assert run(7, pair('1'))['exits'] == 1
    assert run(8, pair())['joins'] == 1
    assert run(9, pair(cap=''))['pending'] == 1
    assert run(12, pair(), Candidate('IPO', '新公司', '789', 'S2', '2026-01-12'))['pending'] == 1
    with store.connection() as conn:
        rows = conn.execute('SELECT member,security_id FROM us_pool_entries').fetchall()
        assert len(rows) == 5 and all(r['security_id'] == 'S1' for r in rows)
        assert sum(r['member'] for r in rows) == 4
    with pytest.raises(ValueError):
        publish(store, DAY, 'close', [], NOW)


def test_issuer_conflict_and_archive():
    store = PostgreSQLStore()
    second = Candidate('B', '乙', '123', 'S2', '2021-01-01')
    third = Candidate('C', '丙', '125', 'S3', '2021-01-01')
    with store.connection() as conn:
        conn.execute("INSERT INTO security_events VALUES ('US','C','retired','2025-01-01','[]','[]','','','')")
    result = publish(store, DAY, 'final', [decide(ITEM, DAY, pair()),
        decide(second, DAY, pair(cap='1000')), decide(third, DAY, pair())], NOW)
    assert result['pending'] == 3 and not result['members']

def test_prices_have_identity_listing_floor_revision_and_rebase_guard():
    from dataclasses import replace
    from evoquant.services.us_history import save_prices, NeedFullHistory
    from evoquant.providers.base import PriceAdjustment
    from test_market_data import _bar
    store = PostgreSQLStore()
    def bar(day):
        return replace(_bar('IPO', day), source='longbridge', adjustment=PriceAdjustment((9, 11, 8, 10), 1))
    bars = [bar(date(2026, 1, d)) for d in (2, 5, 6)]
    assert save_prices(store, ITEM, DAY, bars, full=True)['inserted'] == 2
    assert save_prices(store, ITEM, DAY, bars, full=True)['revisions'] == 0
    assert save_prices(store, ITEM, DAY, [bars[1], replace(bars[2], volume=42)], full=False)['revisions'] == 1
    with pytest.raises(NeedFullHistory):
        save_prices(store, ITEM, DAY, [replace(bars[1], close=9, adjustment=PriceAdjustment((9, 11, 8, 10), .9)), bars[2]], full=False)
    with store.connection() as conn:
        assert conn.execute("SELECT volume FROM us_prices WHERE session=?", (str(DAY),)).fetchone()[0] == 42
        assert conn.execute("SELECT count(*) FROM bar_revisions").fetchone()[0] == 1


def test_daily_runs_once_per_phase_and_respects_pause(monkeypatch):
    import evoquant.services.daily_maintenance as daily
    monkeypatch.setenv('EVOQUANT_SCHEDULER_OWNER', 'nas')
    monkeypatch.setenv('EVOQUANT_DAILY_POOL', '1')
    from evoquant.domain import Market
    from evoquant.services.scheduler import SchedulerService
    store = PostgreSQLStore()
    calls = []
    def work(store, day, phase):
        calls.append((day, phase))
        return {'checked': 10, 'failures': {}}
    monkeypatch.setattr(daily, 'refresh_us', work)
    daily.tick(store, Market.US, NOW)
    daily.tick(store, Market.US, NOW)
    SchedulerService(store).set_enabled(Market.US, False)
    tomorrow = NOW.replace(day=7, hour=12)
    daily.tick(store, Market.US, tomorrow)
    assert calls == [(DAY, 'close')]
    SchedulerService(store).set_enabled(Market.US, True)
    daily.tick(store, Market.US, tomorrow)
    assert calls[-1] == (DAY, 'final')
    daily.tick(store, Market.US, tomorrow)
    assert len(calls) == 2


def test_dynamic_page_and_health_keep_original_universe_separate():
    from evoquant.services.stock_pool import StockPoolService
    from evoquant.services.data_overview import DataOverviewService
    store = PostgreSQLStore()
    publish(store, DAY, 'final', [decide(ITEM, DAY, pair())], NOW)
    service = StockPoolService(store)
    query = dict(page=1, page_size=10, market=None, query='ipo')
    assert service.page(**query)['total'] == 0
    page = service.dynamic_page(**query, view='members')
    assert page['total'] == 1 and page['items'][0]['bar_count'] == 0
    assert service.dynamic_page(**query, view='pending')['total'] == 0
    data = DataOverviewService(store).overview()
    us = next(r for r in data['markets'] if r['market'] == 'US')
    assert us['expected'] == us['arrived'] == 0
    assert us['pool']['members'] == 1 and us['pool']['checked'] == 0

def test_final_compares_to_previous_day_and_is_not_retroactive():
    from evoquant.services.us_pool import members_on
    store = PostgreSQLStore()
    initial = decide(ITEM, DAY, pair())
    publish(store, DAY, 'close', [initial], NOW)
    # 复核时次日已开盘。不能用后来才知道的变动覆盖早上的名单。
    after_open = NOW.replace(day=7, hour=16)
    second = Candidate('BBB', '股二', '987', 'S2', '2025-01-01')
    final = publish(store, DAY, 'final', [initial, decide(second, DAY, pair())], after_open)
    assert final['joins'] == 2
    assert members_on(store, DAY) == []
    assert members_on(store, DAY.replace(day=7)) == [('S1', 'IPO')]
    assert members_on(store, DAY.replace(day=8)) == [('S2', 'BBB'), ('S1', 'IPO')]


def test_history_isolates_long_break_and_preserves_old_basis_for_short_fetch():
    from dataclasses import replace
    from evoquant.services.us_history import save_prices
    from evoquant.providers.base import PriceAdjustment
    from test_market_data import _bar
    store = PostgreSQLStore()
    def bar(d):
        return replace(_bar('IPO', d), source='longbridge', adjustment=PriceAdjustment((9, 11, 8, 10), 1))
    bars = [bar(date(2025, 9, 3)), bar(date(2025, 12, 24)), bar(date(2025, 12, 26)),
            bar(date(2025, 12, 29)), bar(date(2025, 12, 30)), bar(date(2025, 12, 31)),
            bar(date(2026, 1, 2)), bar(date(2026, 1, 5)), bar(DAY)]
    item = replace(ITEM, listed_on='2020-01-01')
    result = save_prices(store, item, DAY, bars, full=True)
    assert result['first'] == '2025-12-24' and result['isolated'] == 1
    rebased = [replace(b, open=4.5, high=5.5, low=4, close=5,
                       adjustment=PriceAdjustment((9, 11, 8, 10), .5)) for b in bars[2:]]
    save_prices(store, item, DAY, rebased, full=True)
    with store.connection() as conn:
        rows = conn.execute("SELECT close,raw_close FROM us_prices WHERE security_id='S1'").fetchall()
        assert len(rows) == 8 and all(tuple(r) == (5, 10) for r in rows)
        assert conn.execute("SELECT count(*) FROM bar_revisions").fetchone()[0] == 8
