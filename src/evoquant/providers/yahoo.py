from __future__ import annotations

import math
import os
import platform
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from io import StringIO
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from curl_cffi.requests import Session
from curl_cffi.requests.exceptions import ConnectionError, ProxyError, Timeout

from evoquant.domain import Market
from evoquant.providers.base import PriceAdjustment, ProviderBar, ProviderInstrument


def yahoo_proxy(configured: str | None) -> str | None:
    """按运行主机选择出口，原生 Mac 不继承 Docker 容器专用的宿主机别名。"""
    if 'EVOQUANT_YAHOO_PROXY' in os.environ:
        return os.environ['EVOQUANT_YAHOO_PROXY'] or None
    if 'EVOQUANT_US_PROXY' in os.environ:
        return os.environ['EVOQUANT_US_PROXY'] or None
    if configured and platform.system() == 'Darwin' and urlsplit(configured).hostname == 'host.docker.internal':
        return None
    return configured


class _YahooSession(Session):
    """yfinance 会把下载错误转为空表，在会话层先提取脱敏的失败类别。"""

    def __init__(self, on_error: Callable[[int, bool], str], **kwargs):
        super().__init__(**kwargs)
        self._on_error = on_error

    def request(self, *args, **kwargs):
        try:
            response = super().request(*args, **kwargs)
        except (ProxyError, ConnectionError, Timeout) as exc:
            reason = self._on_error(exc.code, False)
            raise type(exc)(reason, code=exc.code) from None
        if response.status_code in (403, 429) and urlsplit(response.url).hostname in {
            'query1.finance.yahoo.com', 'query2.finance.yahoo.com'
        }:
            self._on_error(response.status_code, b'mainland china' in response.content[:8192].lower())
        return response


class YahooFinanceProvider:
    name = "yfinance"

    def __init__(self, *, proxy: str | None = None, session_factory: Callable | None = None):
        self.proxy = proxy or yahoo_proxy(None)
        if self.proxy:
            parsed = urlsplit(self.proxy)
            if parsed.scheme not in {'http', 'https', 'socks5', 'socks5h'} or not parsed.hostname:
                raise ValueError('Yahoo代理需配置有效的HTTP或SOCKS地址')
        self._session_factory = session_factory
        self._session = None
        self.failures: dict[str, str] = {}
        self._request_error = ''
        self._resume_at = 0.0

    def _record_error(self, code: int, regional: bool = False) -> str:
        if code == 403:
            reason = 'Yahoo当前地区不可用（HTTP 403）' if regional else 'Yahoo访问被拒绝（HTTP 403）'
        elif code == 429:
            reason = 'Yahoo频率受限（HTTP 429）'
        elif self.proxy:
            reason = {5: 'Yahoo代理地址无法解析', 28: 'Yahoo代理请求超时'}.get(code, 'Yahoo代理连接失败')
        else:
            reason = {28: 'Yahoo网络请求超时', 35: 'Yahoo网络握手失败'}.get(code, 'Yahoo网络请求失败')
        self._request_error = reason
        if self.proxy or code in (403, 429):
            self._resume_at = time.monotonic() + (300 if code in (5, 403) else 60)
        return reason

    def _session_options(self) -> dict:
        # 即使切回直连也要显式更换会话，避免 yfinance 复用上一个代理。
        if self._session is None:
            options = {'impersonate': 'chrome'}
            if self.proxy:
                options['proxy'] = self.proxy
            if self._session_factory:
                self._session = self._session_factory(**options)
            else:
                self._session = _YahooSession(self._record_error, **options)
        return {'session': self._session}

    def listing_dates(self, symbols: list[str]) -> dict[str, date]:
        """Yahoo首次交易日作为上市时间参考，不使用本地行情首日推断。"""
        import logging
        import yfinance as yf
        if time.monotonic() < self._resume_at:
            return {}
        options = self._session_options()

        def fetch(symbol: str):
            try:
                ticker = yf.Ticker(symbol, **options)
                ticker.history(period='5d', timeout=8, auto_adjust=False)
                metadata = ticker.get_history_metadata()
                first_trade = metadata.get('firstTradeDate')
                # 新版yfinance已将源时间戳转换为交易所时区的Timestamp。
                if isinstance(first_trade, datetime):
                    if first_trade.tzinfo is None:
                        return symbol, None
                    listed = first_trade.astimezone(ZoneInfo(metadata['exchangeTimezoneName'])).date()
                elif isinstance(first_trade, date):
                    listed = first_trade
                elif isinstance(first_trade, (int, float)) and not isinstance(first_trade, bool):
                    listed = datetime.fromtimestamp(first_trade, ZoneInfo(metadata['exchangeTimezoneName'])).date()
                else:
                    return symbol, None
                return symbol, listed if date(1800, 1, 1) <= listed <= date.today() else None
            except Exception:
                # 第三方异常可能携带代理或请求参数，不输出原文。
                logging.getLogger(__name__).warning('Yahoo首次交易日读取失败，symbol=%s', symbol)
                return symbol, None

        with ThreadPoolExecutor(max_workers=4) as pool:
            return {symbol: listed for symbol, listed in pool.map(fetch, symbols) if listed is not None}

    def sync_instruments(self, index_id: str) -> list[ProviderInstrument]:
        if index_id in {'SP1500', 'CSI1800'}:
            from evoquant.providers.index_universe import IndexUniverseProvider
            return IndexUniverseProvider().fetch(Market.US if index_id == 'SP1500' else Market.CN)
        if index_id not in {"SP500", "ALL"}:
            raise ValueError("YahooFinanceProvider supports SP500 or ALL instruments")
        try:
            import pandas as pd
            import requests
        except ImportError as exc:
            raise RuntimeError("pandas and requests are required for Yahoo instrument sync") from exc

        if index_id == "ALL":
            try:
                response = requests.get(
                    "https://www.sec.gov/files/company_tickers.json",
                    headers={"User-Agent": "EvoQuant Research Team admin@evoquant.com"},
                    timeout=20,
                )
                response.raise_for_status()
                data = response.json()
            except Exception as exc:
                raise RuntimeError(f"SEC US instrument sync failed: {exc}") from exc
            
            instruments: list[ProviderInstrument] = []
            for item in data.values():
                symbol = str(item["ticker"]).strip().upper()
                if symbol.isalpha() and len(symbol) <= 4:
                    instruments.append(
                        ProviderInstrument(
                            symbol=symbol,
                            market=Market.US,
                            name=str(item["title"]),
                            name_zh=symbol,
                            exchange="US",
                            currency="USD",
                            sector="General",
                            index_membership="ALL",
                            tradable=True,
                            lot_size=1,
                        )
                    )
            return instruments

        try:
            response = requests.get(
                "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies",
                headers={"User-Agent": "EvoQuant research data sync/0.1"},
                timeout=20,
            )
            response.raise_for_status()
            tables = pd.read_html(StringIO(response.text))
        except Exception as exc:
            raise RuntimeError(f"S&P 500 instrument sync failed: {exc}") from exc
        frame = tables[0]
        instruments: list[ProviderInstrument] = []
        for row in frame.to_dict("records"):
            symbol = str(row["Symbol"]).replace(".", "-")
            instruments.append(
                ProviderInstrument(
                    symbol=symbol,
                    market=Market.US,
                    name=str(row["Security"]),
                    name_zh=symbol,
                    exchange=str(row.get("Exchange", "")),
                    currency="USD",
                    sector=str(row.get("GICS Sector", "")),
                    index_membership="SP500",
                    tradable=True,
                    lot_size=1,
                )
            )
        return instruments

    def sync_bars(
        self,
        symbols: list[str],
        market: Market,
        start: date,
        end: date,
        timeframe: str = "1d",
    ) -> list[ProviderBar]:
        if market not in {Market.US, Market.CN}:
            raise ValueError("YahooFinanceProvider only supports US/CN market bars")
        try:
            import yfinance as yf
        except ImportError as exc:
            raise RuntimeError("yfinance is required for Yahoo bar sync") from exc

        self.failures = {}
        if not symbols:
            return []
        if time.monotonic() < self._resume_at:
            self.failures = dict.fromkeys(symbols, self._request_error)
            return []
        self._request_error = ''

        tickers = {symbol: (symbol + ('.SS' if symbol.startswith('6') else '.SZ'))
                   if market is Market.CN else symbol for symbol in symbols}
        if market is Market.CN and symbols == ['000300.SH']:
            tickers = {'000300.SH': '000300.SS'}
        elif market is Market.CN and any(not symbol.isdigit() or len(symbol) != 6 or symbol[0] not in '036' for symbol in symbols):
            raise ValueError('Yahoo A股仅支持沪深六位股票代码')

        options = self._session_options()
        try:
            frame = yf.download(
                tickers=" ".join(tickers.values()),
                start=start.isoformat(),
                end=(end + timedelta(days=1)).isoformat(),
                interval=timeframe,
                group_by="ticker",
                auto_adjust=False,
                actions=True,
                progress=False,
                threads=4,
                timeout=8,
                **options,
            )
        except (ProxyError, ConnectionError, Timeout) as exc:
            reason = self._record_error(exc.code)
            self.failures = dict.fromkeys(symbols, reason)
            return []
        bars: list[ProviderBar] = []
        if self._request_error:
            self.failures = dict.fromkeys(symbols, self._request_error)
        if frame.empty:
            return bars

        for symbol in symbols:
            symbol_frame = _symbol_frame(frame, tickers[symbol])
            for index, row in symbol_frame.iterrows():
                if _has_missing_price_row(row):
                    continue
                session = index.date()
                if not start <= session <= end:
                    continue
                close = float(row.get("Adj Close", row["Close"]))
                raw_close = float(row["Close"])
                if raw_close <= 0 or close <= 0 or not math.isfinite(raw_close) or not math.isfinite(close):
                    continue
                adjustment = close / raw_close
                volume = float(row["Volume"])
                original = tuple(float(row[key]) for key in ("Open", "High", "Low", "Close"))
                bars.append(
                    ProviderBar(
                        symbol=symbol,
                        market=market,
                        session=session,
                        open=float(row["Open"]) * adjustment,
                        high=float(row["High"]) * adjustment,
                        low=float(row["Low"]) * adjustment,
                        close=close,
                        volume=volume,
                        amount=close * volume,
                        adjusted="Adj Close" in row,
                        suspended=False,
                        limit_up=False,
                        limit_down=False,
                        source=f"{self.name}:ohlc-v2",
                        adjustment=PriceAdjustment(original, adjustment,
                            _corporate_action(row.get("Dividends")), _corporate_action(row.get("Stock Splits"))),
                    )
                )
        for bar in bars:
            self.failures.pop(bar.symbol, None)
        return bars


def _corporate_action(value) -> float:
    return float(value) if value is not None and math.isfinite(value) and value > 0 else 0


def _symbol_frame(frame, symbol: str):
    if hasattr(frame.columns, "nlevels") and frame.columns.nlevels > 1:
        if symbol not in frame.columns.get_level_values(0):
            return frame.iloc[0:0]
        return frame[symbol]
    return frame


def _has_missing_price_row(row) -> bool:
    for field in ("Open", "High", "Low", "Close", "Volume"):
        value = row.get(field)
        if value is None:
            return True
        try:
            if math.isnan(float(value)):
                return True
        except (TypeError, ValueError):
            return True
    adjusted_close = row.get("Adj Close")
    if adjusted_close is not None:
        try:
            return math.isnan(float(adjusted_close))
        except (TypeError, ValueError):
            return True
    return False
