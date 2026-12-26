"""公司行动不改写历史日线，证据不足不推断退市。"""
from datetime import date, timedelta

import pytest

from evoquant.domain import Market
from evoquant.providers.base import ProviderBar, PriceAdjustment
from evoquant.providers.us_listing import parse_halts, parse_directory, resolve_filing
from evoquant.services.bar_sync import BarSyncJobService
from evoquant.services.instruments import InstrumentMaster, InstrumentRecord
from evoquant.services.manual_instruments import ManualInstrumentService
from evoquant.services.market_data import MarketDataService
from evoquant.services.security_lifecycle import (
    Action, Catalog, Lifecycle, matching_series, eligible,
)
from evoquant.storage import PostgreSQLStore

DAY = date(2026, 12, 24)
US = Market.US


def record(symbol):
    return InstrumentRecord(symbol, US, symbol, '', 'N', 'USD', '', 'SP600', True, 1)


def bar(symbol, day, price=50, volume=1000):
    return ProviderBar(symbol, US, day, price, price, price, price, volume, price*volume,
                       True, False, False, False, 'fixture', PriceAdjustment((price,)*4, 1))


class Quotes:
    name = 'fixture'

    def __init__(self):
        self.requested = []

    def sync_bars(self, symbols, market, start, end, timeframe='1d'):
        self.requested.extend(symbols)
        return [bar(s, end-timedelta(days=i)) for s in symbols for i in range(12)]


def action(symbol, kind='cash', related=(), activate=()):
    return Action(symbol, kind, DAY, related, activate, 'https://www.sec.gov/Archives/a.htm', '核对交割')


def instrument_store():
    store = PostgreSQLStore()
    InstrumentMaster(store).upsert_many([record(x) for x in ('OLD', 'SAFE', 'OTHER')])
    MarketDataService(store).sync_bars(Quotes(), ['OLD'], US, DAY-timedelta(days=14), DAY)
    return store


def active(store):
    return {r.symbol for r in InstrumentMaster(store).list_by_market(US) if r.tradable}


def history(store):
    with store.connection() as conn:
        return [conn.execute("SELECT * FROM market_bars WHERE symbol='OLD' ORDER BY session").fetchall(),
                conn.execute("SELECT * FROM market_bar_adjustments WHERE symbol='OLD' ORDER BY session").fetchall()]


def test_archive_survives_replacement_retry_manual_add_and_direct_sync():
    store = instrument_store()
    events = Lifecycle(store)
    old = history(store)
    assert len(old[0]) == len(old[1]) == 12
    events.apply([action('OLD')], DAY)
    events.apply([action('OLD')], DAY)
    InstrumentMaster(store).replace_universe(US, [record('OLD'), record('SAFE')])
    assert active(store) == {'SAFE'}
    provider = Quotes()
    with pytest.raises(ValueError):
        ManualInstrumentService(store).add(US, 'OLD', provider)
    job = MarketDataService(store).sync_bars(provider, ['SAFE','OLD'], US, DAY, DAY)
    assert job.total_symbols == 1 and provider.requested == ['SAFE']
    with store.connection() as conn:
        assert eligible(conn, US, ['OLD','SAFE'], DAY) == ['SAFE']
        assert eligible(conn, Market.CN, ['OLD'], DAY) == ['OLD']
    assert history(store) == old
    assert len(events.report()['events']) == 1


def test_rename_creates_new_series_without_activating_cash_or_exchange_targets():
    store = instrument_store()
    old = history(store)
    a = action('OLD', 'rename', ('NEW',), ('NEW',))
    data = {'NEW': ('New Inc.', 'NYSE', 23)}
    svc = Lifecycle(store)
    svc.apply([a, action('OTHER','exchange',('PAY',))], DAY, data)
    assert active(store) == {'SAFE', 'NEW'}
    assert history(store) == old
    assert 'PAY' not in active(store)
    assert svc.report()['counts'] == {'rename': 1,'exchange': 1}
    with pytest.raises(ValueError):
        svc.apply([action('SAFE'),action('OLD','exchange',('X',))], DAY)
    assert 'SAFE' in active(store)


def test_cannot_activate_existing_or_reused_symbol_or_future_action():
    store = instrument_store()
    svc = Lifecycle(store)
    with pytest.raises(ValueError):
        svc.apply([action('OLD','rename',('SAFE',),('SAFE',))], DAY, {'SAFE':('New', 'NYSE', 1)})
    with pytest.raises(ValueError):
        svc.apply([action('OLD')], DAY-timedelta(days=1))
    svc.apply([action('OLD','reuse',('SAFE',))], DAY)
    assert active(store) == {'SAFE','OTHER'}
    assert len(history(store)[0]) == 12


def test_daily_directory_absence_does_not_delist_but_cik_change_blocks_and_halt_expires():
    store = instrument_store()
    svc = Lifecycle(store)
    yesterday = DAY-timedelta(days=1)
    sec = {'SAFE':('Safe','NYSE',1),'OLD':('Old','NYSE',2),'OTHER':('Other','NYSE',3)}
    svc.review(yesterday, Catalog(set(sec), sec, set()), Quotes())
    sec['OLD'] = ('Unrelated','NYSE',4)
    svc.review(DAY, Catalog({'OTHER','OLD'}, sec, {'OTHER'}), Quotes())
    assert 'SAFE' in svc.report()['review']
    assert active(store) == {'SAFE','OTHER'}
    with store.connection() as conn:
        assert eligible(conn, US, ['OLD','OTHER','SAFE'], DAY) == ['SAFE']
        assert eligible(conn, US, ['OLD','OTHER','SAFE'], DAY+timedelta(days=1)) == ['OTHER','SAFE']
    job = BarSyncJobService(store).create_job(US, mode='incremental', target_symbols=['OLD','SAFE'])
    assert job.target_symbols == ('SAFE',)


def test_same_cik_is_not_enough_and_prices_alone_are_not_identity():
    prior = [(DAY-timedelta(days=i), 100, 500) for i in range(1,11)]
    bars = [bar('NEW', day, 50, 500) for day,_,_ in prior]
    assert matching_series(prior, bars)
    assert not matching_series(prior, bars[:2])
    assert not matching_series(prior, [bar('NEW', day) for day,_,_ in prior])
    assert not matching_series(prior, [bar('NEW', prior[0][0], 10, 500), *bars[1:]])
    sec = {'NEW': ('Company','NYSE',1)}
    assert resolve_filing('OLD',1,sec,'The company plans to change its symbol to NEW.',False) is None
    assert resolve_filing('OLD',1,sec,'The merger was completed.',False) is None
    assert resolve_filing('OLD',1,{},'The merger was completed. Each share was converted into the right to receive $12 in cash.',True) == ('cash', ())
    assert resolve_filing('OLD',1,sec,'The trading symbol changed from OLD to NEW.',False) == ('rename', ('NEW',))


def test_halt_only_skips_entire_session_and_directory_must_be_complete():
    xml = '<rss><channel>' + ''.join(
        f'<item><IssueSymbol>{s}</IssueSymbol><HaltDate>12/24/2026</HaltDate><HaltTime>{h}</HaltTime><ResumptionDate>{r}</ResumptionDate></item>'
        for s,h,r in [('PART','12:10:00',''), ('FULL','08:30:00',''),('BACK','08:30:00','12/24/2026')]
    ) + '</channel></rss>'
    assert parse_halts(xml, DAY) == {'FULL'}
    with pytest.raises(ValueError):
        parse_directory('Symbol|Security Name|Test Issue\nAAPL|Apple|N', DAY)


def test_daily_scan_handles_sec_lag_requires_both_form_25_and_completed_merger(monkeypatch):
    from evoquant.providers.us_listing import USListingProvider
    import json

    store = instrument_store()
    provider = USListingProvider()
    evidence = {'cik': '0000000023', 'filings': {'recent': {
        'form': ['25-NSE', '8-K'], 'accessionNumber': ['0000000023-26-000004', '0000000023-26-000003'],
        'primaryDocument': ['a.htm','b.htm'], 'filingDate': ['2026-12-23']*2,
        'reportDate': ['', '2026-12-23'], 'items': ['', '2.01,3.01,5.01'],
    }}}
    calls = []
    def read(url):
        calls.append(url)
        if url.endswith('json'):
            return json.dumps(evidence)
        return ('<p>Common Stock OLD Nasdaq</p><p>Completion on December 23, 2026 of the transactions '
                'under the Merger Agreement. Each share of common stock was converted into the right '
                'to receive $20.50 per share in cash, without interest.</p>')

    monkeypatch.setattr(provider, '_read', read)
    catalog = Catalog({'OTHER', 'SAFE'}, {'OLD': ('Old', 'Nasdaq', 23)}, set())
    original = history(store)
    svc = Lifecycle(store, provider)
    svc.review(DAY, catalog, Quotes())
    assert len(calls) == 2
    assert svc.report()['counts'] == {'cash': 1}
    assert svc.report()['events'][0]['effective_on'] == date(2026, 12, 23)
    assert 'OLD' not in active(store)
    assert history(store) == original


def test_daily_scan_rename_and_failed_price_crosscheck():
    class Filings:
        def filing(self, symbol, cik, catalog, day):
            return ('rename', ('NEW',), 'https://www.sec.gov/Archives/old.htm', day)

    store = instrument_store()
    quotes = Quotes()
    service = Lifecycle(store, Filings())
    sec = {'OLD': ('Old','NYSE',23)}
    service.review(DAY-timedelta(days=1), Catalog({'OTHER','SAFE','OLD'}, sec, set()), quotes)
    service.review(DAY, Catalog({'OTHER','SAFE','NEW'}, {'NEW':('Old','NYSE',23)}, set()), quotes)
    assert active(store) == {'SAFE','OTHER','NEW'}
    assert 'OLD' not in service.report()['review']


def test_offline_failure_keeps_eligibility_and_limits_refresh(monkeypatch):
    from evoquant.providers.us_listing import USListingProvider

    store = instrument_store()
    provider = USListingProvider()
    attempts = []
    def outage(day):
        attempts.append(day)
        raise TimeoutError

    monkeypatch.setattr(provider, 'catalog', outage)
    lifecycle = Lifecycle(store, provider)
    lifecycle.check_daily(DAY)
    lifecycle.check_daily(DAY)
    assert len(attempts) == 1 and lifecycle.report()['warnings']
    assert active(store) == {'OLD','SAFE','OTHER'}


def test_split_off_historical_download_cannot_cross_effective_session():
    store = instrument_store()
    issuer = {'AAA':('A','NYSE',1), 'BBB':('B','NYSE',2)}
    split = action('OLD','spinoff',('AAA','BBB'),('AAA','BBB'))
    pending = Lifecycle(store).apply([split], DAY, issuer, preview=True)
    assert pending == ['OLD'] and 'OLD' in active(store) and 'AAA' not in active(store)
    Lifecycle(store).apply([split], DAY, issuer)
    MarketDataService(store).sync_bars(Quotes(), ['AAA','BBB'], US, DAY-timedelta(days=20), DAY)
    with store.connection() as conn:
        for table in ('market_bars','market_bar_adjustments'):
            rows = conn.execute(f"SELECT symbol,session FROM {table} WHERE symbol IN ('AAA','BBB')").fetchall()
            assert len(rows) == 2 and all(r['session'] == DAY.isoformat() for r in rows)


def test_scheduled_attempt_avoids_archive_and_all_day_halt():
    from datetime import datetime, timezone
    store = instrument_store()
    svc = Lifecycle(store)
    svc.apply([action('OTHER')], DAY)
    svc.review(DAY, Catalog({'OLD','SAFE'}, {}, {'SAFE'}), Quotes())
    job = BarSyncJobService(store).create_scheduled_attempt(US, DAY, ['OTHER','SAFE'], now=datetime.now(timezone.utc))
    assert job is None
