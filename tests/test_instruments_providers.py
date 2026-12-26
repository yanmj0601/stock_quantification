from datetime import date
import sys
from types import SimpleNamespace

import pytest

from evoquant.domain import Market
from evoquant.providers.tiingo import TiingoProvider
from evoquant.providers.yahoo import YahooFinanceProvider


def test_yahoo_proxy_session_is_reused_and_concurrency_is_bounded(monkeypatch):
    pd = pytest.importorskip('pandas')
    calls, sessions = [], []
    def session_factory(**kwargs):
        session = object()
        sessions.append((kwargs, session))
        return session
    monkeypatch.setenv('EVOQUANT_US_PROXY', 'socks5h://host.docker.internal:1082')
    monkeypatch.setitem(sys.modules, 'yfinance', SimpleNamespace(download=lambda **kwargs: calls.append(kwargs) or pd.DataFrame()))
    provider = YahooFinanceProvider(session_factory=session_factory)
    for _ in range(2):
        provider.sync_bars(['AAPL'], Market.US, date(2026, 1, 1), date(2026, 1, 3))
    assert len(sessions) == 1
    assert sessions[0][0] == {'impersonate': 'chrome', 'proxy': 'socks5h://host.docker.internal:1082'}
    assert all(call['session'] is sessions[0][1] and call['threads'] == 4 for call in calls)


def test_yahoo_cn_maps_exchange_suffix_and_keeps_internal_symbol(monkeypatch):
    pd = pytest.importorskip('pandas'); calls = []
    columns = pd.MultiIndex.from_product([['600519.SS', '000001.SZ'], ['Open','High','Low','Close','Adj Close','Volume']])
    frame = pd.DataFrame([[100,105,99,104,103,1000]*2], index=pd.to_datetime(['2026-01-02']), columns=columns)
    monkeypatch.setitem(sys.modules, 'yfinance', SimpleNamespace(download=lambda **kwargs: calls.append(kwargs) or frame))
    rows = YahooFinanceProvider().sync_bars(['600519','000001'], Market.CN, date(2026,1,1), date(2026,1,3))
    assert calls[0]['tickers'] == '600519.SS 000001.SZ'
    assert {row.symbol for row in rows} == {'600519','000001'}
    assert all(row.market is Market.CN and row.adjusted for row in rows)
from evoquant.services.instruments import InstrumentMaster, InstrumentRecord
from evoquant.storage import PostgreSQLStore


def test_instrument_master_upserts_and_prefers_chinese_name(tmp_path):
    store = PostgreSQLStore()
    master = InstrumentMaster(store)

    master.upsert_many(
        [
            InstrumentRecord(
                symbol="AAPL",
                market=Market.US,
                name="Apple Inc.",
                name_zh="苹果公司",
                exchange="NASDAQ",
                currency="USD",
                sector="Technology",
                index_membership="SP500",
                tradable=True,
                lot_size=1,
            )
        ]
    )

    listed = master.list_by_market(Market.US)

    assert len(listed) == 1
    assert listed[0].symbol == "AAPL"
    assert listed[0].name_zh == "苹果公司"


def test_tiingo_provider_reads_adjusted_daily_bars(monkeypatch):
    calls: list[dict] = []

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return [
                {
                    "date": "2026-01-02T00:00:00.000Z",
                    "open": 100,
                    "high": 105,
                    "low": 99,
                    "close": 104,
                    "volume": 1000,
                    "adjOpen": 50,
                    "adjHigh": 52.5,
                    "adjLow": 49.5,
                    "adjClose": 52,
                    "adjVolume": 2000,
                }
            ]

    def fake_get(url, headers, params, timeout):
        calls.append({"url": url, "headers": headers, "params": params, "timeout": timeout})
        return Response()

    monkeypatch.setitem(sys.modules, "requests", SimpleNamespace(get=fake_get))

    bars = TiingoProvider(api_key="secret").sync_bars(
        ["AAPL"], Market.US, date(2026, 1, 1), date(2026, 1, 31)
    )

    assert calls[0]["url"] == "https://api.tiingo.com/tiingo/daily/aapl/prices"
    assert calls[0]["headers"]["Authorization"] == "Token secret"
    assert calls[0]["params"] == {
        "startDate": "2026-01-01",
        "endDate": "2026-01-31",
        "resampleFreq": "daily",
    }
    assert calls[0]["timeout"] == 20
    assert len(bars) == 1
    assert bars[0].symbol == "AAPL"
    assert bars[0].close == 52.0
    assert bars[0].volume == 2000.0
    assert bars[0].amount == 104000.0
    assert bars[0].source == "tiingo"


def test_tiingo_provider_requires_api_key(monkeypatch):
    monkeypatch.delenv("TIINGO_API_KEY", raising=False)

    with pytest.raises(RuntimeError, match="TIINGO_API_KEY"):
        TiingoProvider()


def test_tiingo_provider_retries_rate_limited_requests(monkeypatch):
    calls: list[str] = []
    sleeps: list[float] = []

    class Response:
        def __init__(self, status_code: int):
            self.status_code = status_code
            self.headers = {"Retry-After": "2"} if status_code == 429 else {}

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(f"{self.status_code} error")

        def json(self):
            return [
                {
                    "date": "2026-01-02T00:00:00.000Z",
                    "open": 100,
                    "high": 105,
                    "low": 99,
                    "close": 104,
                    "volume": 1000,
                }
            ]

    responses = [Response(429), Response(200)]

    def fake_get(url, headers, params, timeout):
        calls.append(url)
        return responses.pop(0)

    monkeypatch.setitem(sys.modules, "requests", SimpleNamespace(get=fake_get))

    bars = TiingoProvider(
        api_key="secret",
        max_retries=1,
        sleep=sleeps.append,
    ).sync_bars(["AAPL"], Market.US, date(2026, 1, 1), date(2026, 1, 31))

    assert len(calls) == 2
    assert sleeps == [2.0]
    assert len(bars) == 1


def test_yahoo_provider_handles_single_symbol_multiindex_download(monkeypatch):
    pd = pytest.importorskip("pandas")
    columns = pd.MultiIndex.from_product(
        [["AAPL"], ["Open", "High", "Low", "Close", "Adj Close", "Volume"]],
        names=["Ticker", "Price"],
    )
    frame = pd.DataFrame(
        [[100.0, 105.0, 99.0, 104.0, 103.5, 1000.0]],
        index=pd.to_datetime(["2026-01-02"]),
        columns=columns,
    )
    monkeypatch.setitem(
        sys.modules,
        "yfinance",
        SimpleNamespace(download=lambda **_kwargs: frame),
    )

    bars = YahooFinanceProvider().sync_bars(
        ["AAPL"], Market.US, date(2026, 1, 1), date(2026, 1, 31)
    )

    assert len(bars) == 1
    assert bars[0].symbol == "AAPL"
    assert bars[0].close == 103.5
    assert bars[0].amount == 103500.0


def test_yahoo_provider_skips_rows_with_missing_ohlcv(monkeypatch):
    pd = pytest.importorskip("pandas")
    columns = pd.MultiIndex.from_product(
        [["AAPL"], ["Open", "High", "Low", "Close", "Adj Close", "Volume"]],
        names=["Ticker", "Price"],
    )
    frame = pd.DataFrame(
        [
            [100.0, 105.0, 99.0, 104.0, 103.5, 1000.0],
            [None, 106.0, 101.0, 105.0, 104.5, 1100.0],
        ],
        index=pd.to_datetime(["2026-01-02", "2026-01-03"]),
        columns=columns,
    )
    monkeypatch.setitem(
        sys.modules,
        "yfinance",
        SimpleNamespace(download=lambda **_kwargs: frame),
    )

    bars = YahooFinanceProvider().sync_bars(
        ["AAPL"], Market.US, date(2026, 1, 1), date(2026, 1, 31)
    )

    assert len(bars) == 1
    assert bars[0].session == date(2026, 1, 2)


def test_yahoo_provider_fetches_sp500_html_with_http_client(monkeypatch):
    pd = pytest.importorskip("pandas")
    calls: list[dict] = []

    class Response:
        text = "<table></table>"

        def raise_for_status(self):
            return None

    def fake_get(url, headers, timeout):
        calls.append({"url": url, "headers": headers, "timeout": timeout})
        return Response()

    def fake_read_html(html):
        assert "List_of_S%26P_500_companies" not in str(html)
        return [
            pd.DataFrame(
                [
                    {
                        "Symbol": "BRK.B",
                        "Security": "Berkshire Hathaway",
                        "GICS Sector": "Financials",
                    }
                ]
            )
        ]

    monkeypatch.setitem(sys.modules, "requests", SimpleNamespace(get=fake_get))
    monkeypatch.setattr(pd, "read_html", fake_read_html)

    instruments = YahooFinanceProvider().sync_instruments("SP500")

    assert calls
    assert "User-Agent" in calls[0]["headers"]
    assert instruments[0].symbol == "BRK-B"
    assert instruments[0].name == "Berkshire Hathaway"


def test_yahoo_uses_same_adjustment_for_all_ohlc(monkeypatch):
    import pandas as pd
    columns = pd.MultiIndex.from_product([['AAPL'], ['Open', 'High', 'Low', 'Close', 'Adj Close', 'Volume']])
    frame = pd.DataFrame([[100, 110, 90, 100, 50, 1000]], index=pd.to_datetime(['2026-01-02']), columns=columns)
    monkeypatch.setitem(sys.modules, 'yfinance', SimpleNamespace(download=lambda **kwargs: frame))
    bar = YahooFinanceProvider().sync_bars(['AAPL'], Market.US, date(2026,1,1), date(2026,1,3))[0]
    assert (bar.open, bar.high, bar.low, bar.close) == (50, 55, 45, 50)
    assert bar.source == 'yfinance:ohlc-v2'


def test_tiingo_backup_keeps_successes_when_one_symbol_fails(monkeypatch):
    import requests
    calls=[]
    class Response:
        def raise_for_status(self): pass
        def json(self):
            return [{'date':'2026-01-02','adjOpen':10,'adjHigh':11,'adjLow':9,'adjClose':10,'adjVolume':100}]
    def get(url,**kwargs):
        calls.append(url)
        if '/bad/' in url: raise requests.Timeout()
        return Response()
    monkeypatch.setattr(requests,'get',get)
    bars=TiingoProvider(api_key='test').sync_bars(['AAA','BAD','BBB'],Market.US,date(2026,1,1),date(2026,1,5))
    assert [bar.symbol for bar in bars]==['AAA','BBB']
    assert len(calls)==3
