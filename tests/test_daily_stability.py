"""缺失计数、复核终值与复权基准的回归检查。"""
from dataclasses import replace
from datetime import date

from evoquant.domain import Market
from evoquant.providers.base import PriceAdjustment
from evoquant.providers.longbridge import LongbridgeProvider
from evoquant.services.market_data import MarketDataService
from evoquant.storage import PostgreSQLStore
from test_market_data import FakeProvider, _bar

DAY = date(2026, 1, 6)
MON = date(2026, 1, 5)


def test_reports_expected_sessions_and_provider_duplicates():
    store = PostgreSQLStore()
    with store.connection() as conn:
        conn.execute("INSERT INTO instrument_listing_dates VALUES ('US','IPO',?,'test','')", (str(DAY),))
    bar = _bar("A", MON)
    job = MarketDataService(store).sync_bars(
        FakeProvider([bar, bar, _bar("IPO", DAY)]), ["A", "IPO"], Market.US, MON, DAY)
    with store.connection() as conn:
        row = conn.execute("SELECT * FROM market_quality_reports WHERE sync_job_id=?", (job.id,)).fetchone()
        assert (row["missing_bars"], row["duplicate_bars"]) == (1, 1)


def test_recheck_corrects_volume_and_keeps_prior_observation():
    store = PostgreSQLStore()
    svc = MarketDataService(store)
    bar = replace(_bar("CAR", DAY), source="longbridge", volume=96297,
                  adjustment=PriceAdjustment((9, 11, 8, 10), 1))
    svc.sync_bars(FakeProvider([bar]), ["CAR"], Market.US, DAY, DAY)
    from evoquant.services.reconciliation import reconcile
    assert reconcile(store, "CAR", [replace(bar, volume=259554)], DAY) == 1
    assert reconcile(store, "CAR", [replace(bar, volume=259554)], DAY) == 0
    assert svc.list_bars(Market.US, ["CAR"], DAY, DAY)[0].volume == 259554
    with store.connection() as conn:
        row = conn.execute("SELECT previous FROM bar_revisions").fetchall()
        assert len(row) == 1 and "96297" in row[0][0]


def test_recent_uses_regular_session_without_history_quota(monkeypatch):
    calls = []
    def request(self, client, path, payload):
        calls.append((path, payload))
        return {"symbol": "BRK.B.US", "candlesticks": [
            dict(timestamp="1767695400", open="10", low="9", high="11", close="10", volume="25")]}
    monkeypatch.setattr(LongbridgeProvider, "_request", request)
    rows = LongbridgeProvider("a", "b", "c").recent("BRK-B", 5)
    assert len(rows) == 1 and rows[0].session == DAY
    assert [c[1]["adjust_type"] for c in calls] == [0, 1]
    assert all(p == "/v1/quote/candlesticks" and v["trade_session"] == 0 for p, v in calls)

def test_different_scale_cannot_rewrite_short_window():
    from evoquant.services.reconciliation import reconcile
    store = PostgreSQLStore()
    svc = MarketDataService(store)
    bar = replace(_bar('CAR', DAY), source='longbridge', adjustment=PriceAdjustment((9, 11, 8, 10), 1))
    svc.sync_bars(FakeProvider([bar]), ['CAR'], Market.US, DAY, DAY)
    assert reconcile(store, 'CAR', [replace(bar, close=9, adjustment=PriceAdjustment((9, 11, 8, 10), .9))], DAY) == 0
    assert svc.list_bars(Market.US, ['CAR'], DAY, DAY)[0].close == 10


def test_cn_archive_survives_index_refresh():
    from evoquant.services.instruments import InstrumentMaster, InstrumentRecord
    from evoquant.services.security_lifecycle import eligible
    store = PostgreSQLStore()
    master = InstrumentMaster(store)
    with store.connection() as conn:
        conn.execute("INSERT INTO security_events VALUES ('CN','X','delisted','2025-09-01','[]','[]','','','')")
    master.upsert_many([InstrumentRecord("X", Market.CN, "X", "", "SSE", "CNY", "", "CSI", True, 100)])
    assert master.list_by_market(Market.CN) == []
    with store.connection() as conn:
        assert eligible(conn, Market.CN, ["X", "Y"], DAY) == ["Y"]

def test_yahoo_increment_does_not_jump_between_scales():
    from evoquant.providers.failover import FailoverProvider
    store = PostgreSQLStore()
    svc = MarketDataService(store)
    prior = replace(_bar('X', MON, 10.5), source='yfinance:ohlc-v2',
                    adjustment=PriceAdjustment((9, 11, 8, 10), 1.05))
    svc.sync_bars(FakeProvider([prior]), ['X'], Market.US, MON, MON)
    new = replace(_bar('X', DAY), source='yfinance:ohlc-v2',
                  adjustment=PriceAdjustment((9, 11, 8, 10), 1))
    bad = FailoverProvider(FakeProvider([new]), FakeProvider([]))
    assert svc.incremental_sync(bad, ['X'], Market.US, DAY).failed_symbols == 1
    assert [r.close for r in svc.list_bars(Market.US, ['X'], MON, DAY)] == [10.5]
    good = FailoverProvider(FakeProvider([replace(new, session=MON), new]), FakeProvider([]))
    assert svc.incremental_sync(good, ['X'], Market.US, DAY).success_symbols == 1
    assert [r.close for r in svc.list_bars(Market.US, ['X'], MON, DAY)] == [10, 10]


def test_recent_fills_missing_day_only_on_confirmed_overlap():
    from evoquant.services.reconciliation import reconcile
    store = PostgreSQLStore()
    svc = MarketDataService(store)
    def bar(d):
        return replace(_bar("X", d), source="longbridge", adjustment=PriceAdjustment((9, 11, 8, 10), 1))
    days = [date(2025, 12, 31), date(2026, 1, 2), MON, DAY]
    bars = [bar(d) for d in days]
    svc.sync_bars(FakeProvider(bars[:-1]), ['X'], Market.US, days[0], MON)
    reconcile(store, 'X', bars[-2:], DAY)
    assert svc.latest_session(Market.US, ['X']) == MON
    reconcile(store, 'X', bars, DAY)
    assert svc.latest_session(Market.US, ['X']) == DAY


def test_cn_rebase_requires_every_cached_day_and_audits_full_change():
    from evoquant.services.reconciliation import reconcile, FullSeriesRequired
    import pytest
    store = PostgreSQLStore()
    service = MarketDataService(store)
    days = [date(2026, 1, d) for d in (5, 6, 7, 8, 9, 12, 13)]
    bars = [replace(_bar('002475', d), source='baostock', market=Market.CN) for d in days]
    service.sync_bars(FakeProvider(bars), ['002475'], Market.CN, days[0], days[-1])
    revised = [replace(b, open=8.99, high=10.99, low=7.99, close=9.99) for b in bars[:4]] + bars[4:]
    with pytest.raises(FullSeriesRequired):
        reconcile(store, '002475', revised[-5:], days[-1], Market.CN)
    with pytest.raises(ValueError):
        reconcile(store, '002475', revised[1:], days[-1], Market.CN, full=True)
    assert all(b.close == 10 for b in service.list_bars(Market.CN, ['002475'], days[0], days[-1]))
    assert reconcile(store, '002475', revised, days[-1], Market.CN, full=True) == 4
    assert reconcile(store, '002475', revised, days[-1], Market.CN, full=True) == 0
    with store.connection() as conn:
        assert conn.execute("SELECT count(*) FROM bar_revisions").fetchone()[0] == 4

def test_cn_partial_retry_only_requests_missing_symbols(monkeypatch):
    import evoquant.services.daily_maintenance as daily
    from evoquant.services.instruments import InstrumentMaster, InstrumentRecord
    from evoquant.storage import dumps
    store = PostgreSQLStore()
    InstrumentMaster(store).upsert_many([
        InstrumentRecord(s, Market.CN, s, '', 'SZ', 'CNY', '', '', True, 100) for s in ['A', 'B']])
    bars = [replace(_bar(s, DAY), market=Market.CN, source='baostock') for s in ['A', 'B']]
    MarketDataService(store).sync_bars(FakeProvider(bars), ['A', 'B'], Market.CN, DAY, DAY)
    prior = dict(expected=2, checked=1, failures={'B': '无目标日日线'}, corrections=2)
    with store.connection() as conn:
        conn.execute("INSERT INTO daily_checks VALUES ('CN',?,'final','partial',1,'',?)", (str(DAY), dumps(prior)))
    provider = FakeProvider([replace(_bar('B', DAY), market=Market.CN, source='baostock')])
    monkeypatch.setattr(daily, 'BaostockProvider', lambda: provider)
    result = daily.refresh_cn(store, DAY)
    assert provider.calls[0][0] == ('B',)
    assert result == dict(expected=2, checked=2, corrections=2, failures={})

