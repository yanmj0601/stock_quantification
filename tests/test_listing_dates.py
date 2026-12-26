from datetime import date
from types import SimpleNamespace

from evoquant.domain import Market
from evoquant.providers.yahoo import YahooFinanceProvider
from evoquant.providers.baostock import BaostockProvider
from evoquant.services.listing_dates import ListingDateService
from evoquant.storage import PostgreSQLStore


def test_yahoo_uses_source_metadata_date_in_exchange_timezone(monkeypatch):
    import yfinance
    from datetime import datetime, timezone
    epoch = int(datetime(2020, 1, 3, 1, tzinfo=timezone.utc).timestamp())
    class Ticker:
        def __init__(self, symbol, **options):
            self.symbol = symbol
        def history(self, **options):
            pass
        def get_history_metadata(self):
            return {'firstTradeDate': epoch, 'exchangeTimezoneName': 'America/New_York'} if self.symbol == 'GOOD' else {}
    monkeypatch.setattr(yfinance, 'Ticker', Ticker)
    assert YahooFinanceProvider().listing_dates(['GOOD', 'MISSING']) == {'GOOD': date(2020, 1, 2)}


def test_baostock_reads_ipo_date_and_keeps_unknown_missing(monkeypatch):
    import baostock as bs
    import pandas as pd
    monkeypatch.setattr(bs, 'login', lambda: SimpleNamespace(error_code='0'))
    monkeypatch.setattr(bs, 'logout', lambda: None)
    monkeypatch.setattr(bs, 'query_stock_basic', lambda: SimpleNamespace(error_code='0', get_data=lambda: pd.DataFrame([
        {'code': 'sh.600000', 'ipoDate': '1999-11-10'},
        {'code': 'sz.000001', 'ipoDate': ''},
    ])))
    assert BaostockProvider()._listing_dates_direct(['600000', '000001']) == {'600000': date(1999, 11, 10)}


def test_listing_cache_keeps_success_when_refresh_fails_and_throttles_missing():
    store = PostgreSQLStore()
    service = ListingDateService(store)
    class Provider:
        name = 'test'
        calls = 0
        def listing_dates(self, symbols):
            self.calls += 1
            return {'AAA': date(2020, 1, 1)} if self.calls == 1 else {}
    provider = Provider()
    service.refresh(Market.US, ['AAA', 'UNKNOWN'], provider)
    service.refresh(Market.US, ['AAA', 'UNKNOWN'], provider)
    assert provider.calls == 1
    service.refresh(Market.US, ['AAA', 'UNKNOWN'], provider, force=True)
    with store.connection() as conn:
        rows = conn.execute('SELECT symbol,listing_date FROM instrument_listing_dates ORDER BY symbol').fetchall()
    assert [(r['symbol'], r['listing_date']) for r in rows] == [('AAA', '2020-01-01'), ('UNKNOWN', None)]


def test_yahoo_accepts_datetime_metadata_returned_by_recent_yfinance(monkeypatch):
    import yfinance
    import pandas as pd
    class Ticker:
        def __init__(self, symbol, **options):
            pass
        def history(self, **options):
            pass
        def get_history_metadata(self):
            return {'firstTradeDate': pd.Timestamp('1980-12-12 09:30:00', tz='America/New_York'),
                    'exchangeTimezoneName': 'America/New_York'}
    monkeypatch.setattr(yfinance, 'Ticker', Ticker)
    assert YahooFinanceProvider().listing_dates(['AAPL']) == {'AAPL': date(1980, 12, 12)}
