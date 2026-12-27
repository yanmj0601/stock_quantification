"""长桥 OpenAPI 美股历史日线。"""
from __future__ import annotations

import hashlib
import hmac
from functools import lru_cache
import json
import logging
import math
import os
import threading
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import requests

from evoquant.domain import Market
from evoquant.providers.base import PriceAdjustment, ProviderBar, ProviderInstrument
from evoquant.providers.failover import _valid
from evoquant.providers.yahoo import YahooFinanceProvider

logger = logging.getLogger(__name__)
_PATH = '/v1/quote/history-candlesticks'
_DEFAULT_ENDPOINT = 'https://openapi.longbridge.com'
_ENDPOINTS = {_DEFAULT_ENDPOINT, 'https://openapi.longbridge.cn'}
_SIGNED_HEADERS = 'authorization;x-api-key;x-timestamp'
_ENV_KEYS = ('LONGBRIDGE_APP_KEY', 'LONGBRIDGE_APP_SECRET', 'LONGBRIDGE_ACCESS_TOKEN')
_US_TZ = ZoneInfo('America/New_York')
_QUOTA_TZ = ZoneInfo('Asia/Hong_Kong')
_QUOTA_REASON = '长桥月度标的额度已满（301607）'
_REQUEST_LOCK = threading.Lock()
_next_request = 0.0


@lru_cache(maxsize=8)
def _quota_rejections(account: bytes, year: int, month: int) -> set[str]:
    """调度每轮都会创建新适配器，仅在同进程同账户当月共享已确认的拒绝记录。"""
    return set()


class _SymbolQuotaExceeded(Exception):
    """新增标的额度已满，已覆盖的标的仍可查询。"""


class _SourceUnavailable(Exception):
    """账户权限或限流错误，本批停止发送后续请求。"""


class LongbridgeProvider:
    name = 'longbridge'

    def __init__(self, app_key: str, app_secret: str, access_token: str, *,
                 endpoint: str = _DEFAULT_ENDPOINT) -> None:
        if endpoint not in _ENDPOINTS:
            raise ValueError('长桥接口地址必须为长桥官方地址')
        self._endpoint = endpoint
        self._app_key = app_key
        self._app_secret = app_secret
        self._access_token = access_token
        self.failures: dict[str, str] = {}
        self._account: bytes | None = None
        self._quota_month: tuple[int, int] | None = None
        self._rejected_symbols: set[str] = set()

    @classmethod
    def from_env(cls) -> LongbridgeProvider | None:
        values = [os.environ.get(key, '').strip() for key in _ENV_KEYS]
        if not all(values):
            return None
        endpoint = os.environ.get('LONGBRIDGE_HTTP_URL', '').strip().rstrip('/') or _DEFAULT_ENDPOINT
        if endpoint not in _ENDPOINTS:
            logger.warning('长桥 API 地址无效，已停用长桥数据源')
            return None
        provider = cls(*values, endpoint=endpoint)
        # 同一应用可更换授权账户或升级权限，新令牌必须重新核实标的可用性。
        provider._account = hashlib.sha256((values[0] + '\0' + values[2]).encode()).digest()
        return provider

    def sync_instruments(self, index_id: str) -> list[ProviderInstrument]:
        return YahooFinanceProvider().sync_instruments(index_id)

    def sync_bars(self, symbols: list[str], market: Market, start: date,
                  end: date, timeframe: str = '1d') -> list[ProviderBar]:
        self.failures = {}
        if market is not Market.US or timeframe != '1d':
            raise ValueError('长桥适配仅支持美股日线')
        # 额度由账户共享。重启后无法从本机成功记录断定哪些标的可用，只缓存明确拒绝。
        now = datetime.now(_QUOTA_TZ)
        month = (now.year, now.month)
        if month != self._quota_month:
            self._quota_month = month
            self._rejected_symbols = (_quota_rejections(self._account, *month)
                                      if self._account else set())
        result: list[ProviderBar] = []
        unique = list(dict.fromkeys(symbols))
        with requests.Session() as session:
            for index, symbol in enumerate(unique):
                if symbol in self._rejected_symbols:
                    self.failures[symbol] = _QUOTA_REASON
                    continue
                try:
                    bars = self._sync_symbol(session, symbol, start, end)
                    if bars:
                        result.extend(bars)
                        continue
                    reason = '长桥未返回有效日线'
                except _SymbolQuotaExceeded:
                    self._rejected_symbols.add(symbol)
                    reason = _QUOTA_REASON
                except _SourceUnavailable as exc:
                    self.failures.update(dict.fromkeys(unique[index:], str(exc)))
                    logger.warning('本批长桥日线请求已停止，原因=%s', exc)
                    break
                except requests.Timeout:
                    reason = '长桥请求超时'
                except requests.RequestException as exc:
                    status = exc.response.status_code if exc.response is not None else None
                    reason = f'长桥请求失败（HTTP {status}）' if status else '长桥请求失败'
                except (KeyError, TypeError, ValueError, OverflowError, OSError):
                    reason = '长桥行情响应无效'
                self.failures[symbol] = reason
                logger.warning('长桥日线请求失败，股票=%s，原因=%s', symbol, reason)
        return result

    def _sync_symbol(self, session: requests.Session, symbol: str, start: date,
                     end: date) -> list[ProviderBar]:
        ticker = symbol.strip().upper().replace('-', '.')
        code = ticker if ticker.endswith('.US') else f'{ticker}.US'
        bars: list[ProviderBar] = []
        # 每段最多 1000 个自然日，避免达到服务端 1000 根上限造成静默截断。
        while start <= end:
            last = start + timedelta(days=min(999, (end - start).days))
            forward = self._fetch(session, code, start, last, 1)
            if forward:
                original = self._fetch(session, code, start, last, 0)
                invalid = len(forward.keys() ^ original.keys())
                for day in forward.keys() & original.keys():
                    try:
                        bars.append(_paired_bar(symbol, day, forward[day], original[day]))
                    except (KeyError, TypeError, ValueError, OverflowError):
                        invalid += 1
                if invalid:
                    logger.warning('已跳过长桥无法配对或无效的日线，股票=%s，区间=%s至%s，日线数=%d',
                                   symbol, start, last, invalid)
            if last == end:
                break
            start = last + timedelta(days=1)
        return sorted(bars, key=lambda bar: bar.session)

    def _fetch(self, session: requests.Session, code: str, start: date,
               end: date, adjust_type: int) -> dict[date, dict]:
        payload = {
            'symbol': code, 'period': 1000, 'adjust_type': adjust_type, 'query_type': 2,
            'trade_session': 0,
            'date_request': {'start_date': start.strftime('%Y%m%d'), 'end_date': end.strftime('%Y%m%d')},
        }
        data = self._request(session, _PATH, payload)
        if not data:
            return {}
        return self._candles(data, code, start, end)

    def _request(self, session: requests.Session, path: str, data: dict) -> dict:
        body = json.dumps(data, separators=(',', ':')).encode()
        if path == _PATH:
            _wait_for_request_slot()
        else:
            _wait_for_quote_slot()
        timestamp = str(int(time.time()))
        canonical = (
            f'POST|{path}||authorization:{self._access_token}\n'
            f'x-api-key:{self._app_key}\nx-timestamp:{timestamp}\n'
            f'|{_SIGNED_HEADERS}|{hashlib.sha1(body).hexdigest()}'
        )
        digest = f'HMAC-SHA256|{hashlib.sha1(canonical.encode()).hexdigest()}'
        signature = hmac.new(self._app_secret.encode(), digest.encode(), hashlib.sha256).hexdigest()
        response = session.post(
            f'{self._endpoint}{path}', data=body, timeout=20,
            allow_redirects=False,
            headers={
                'Content-Type': 'application/json', 'Authorization': self._access_token,
                'X-Api-Key': self._app_key, 'X-Timestamp': timestamp,
                'X-Api-Signature': f'HMAC-SHA256 SignedHeaders={_SIGNED_HEADERS}, Signature={signature}',
            },
        )
        if response.status_code in (401, 403):
            raise _SourceUnavailable(f'长桥鉴权或权限不足（HTTP {response.status_code}）')
        if response.status_code == 429:
            raise _SourceUnavailable('长桥请求频率受限（HTTP 429）')
        # HTTP 400 也携带额度或频率业务码，先识别这两种情况再处理通用 HTTP 错误。
        try:
            payload = response.json()
        except ValueError:
            response.raise_for_status()
            raise
        status = str(payload.get('code')) if isinstance(payload, dict) else ''
        if status == '301607' and path == _PATH:
            raise _SymbolQuotaExceeded
        if status == '301606':
            raise _SourceUnavailable('长桥请求频率受限（301606）')
        response.raise_for_status()
        if status == '301603':
            return {}
        if status != '0' or not isinstance(payload.get('data'), dict):
            raise ValueError('长桥响应无效')
        return payload['data']

    def snapshots(self, symbols: list[str]) -> dict[str, tuple[dict, dict]]:
        """批量报价和市值必须按代码核对，禁止按响应位置配对。"""
        if not 1 <= len(symbols) <= 500:
            raise ValueError('每批限 1 至 500 个标的')
        codes = {s.replace('-', '.') + '.US': s for s in symbols}
        if len(codes) != len(symbols):
            raise ValueError('长桥代码重复')
        with requests.Session() as client:
            quotes = self._request(client, '/v1/quote/quotes', {'symbol': list(codes)})
            metrics = self._request(client, '/v1/quote/calc-indexes',
                                    {'symbols': list(codes), 'calc_index': [1, 8]})
        def keyed(rows: list[dict]) -> dict:
            found = {}
            for row in rows:
                key = row['symbol']
                if key not in codes or key in found:
                    raise ValueError('长桥批量响应存在意外代码或重复')
                found[key] = row
            return found
        prices = keyed(quotes.get('secu_quote', []))
        values = keyed(metrics.get('security_calc_index', []))
        return {s: (prices.get(code, {}), values.get(code, {})) for code, s in codes.items()}

    def recent(self, symbol: str, count: int = 5) -> list[ProviderBar]:
        """常规时段近期日线，与按月计不同标的数的历史接口分离。"""
        if not 1 <= count <= 1000:
            raise ValueError('近期日线根数无效')
        code = symbol.replace('-', '.') + '.US'
        with requests.Session() as client:
            def candles(adjust: int) -> dict:
                data = self._request(client, '/v1/quote/candlesticks', {
                    'symbol': code, 'count': count, 'period': 1000,
                    'adjust_type': adjust, 'trade_session': 0})
                return self._candles(data, code, date.min, date.max)
            raw, forward = candles(0), candles(1)
        bars = []
        for day in sorted(raw.keys() & forward.keys()):
            try:
                bars.append(_paired_bar(symbol, day, forward[day], raw[day]))
            except (ValueError, TypeError, KeyError, OverflowError):
                logger.warning('长桥近期日线无效 symbol=%s session=%s', symbol, day)
        return bars

    @staticmethod
    def _candles(data: dict, code: str, start: date, end: date) -> dict[date, dict]:
        if data.get('symbol') != code:
            raise ValueError('长桥行情响应无效')
        rows = {}
        conflicts = set()
        for row in data.get('candlesticks', []):
            day = datetime.fromtimestamp(int(row['timestamp']), _US_TZ).date()
            if not start <= day <= end or day in conflicts:
                continue
            if day in rows and rows[day] != row:
                del rows[day]
                conflicts.add(day)
            else:
                rows[day] = row
        if conflicts:
            logger.warning('已跳过长桥同日数据冲突，股票=%s，交易日=%s',
                           code, ','.join(day.isoformat() for day in sorted(conflicts)))
        return rows


def _paired_bar(symbol: str, day: date, adjusted: dict, raw: dict) -> ProviderBar:
    o, h, l, c = _ohlc(adjusted)
    raw_ohlc = _ohlc(raw)
    raw_open, raw_high, raw_low, raw_close = raw_ohlc
    if (not all(math.isfinite(value) and value > 0 for value in raw_ohlc)
            or raw_low > min(raw_open, raw_close) or raw_high < max(raw_open, raw_close)):
        raise ValueError('长桥原始日线无效')
    # 较早的日线可能没有成交额，用未复权收盘价与成交量估算。
    turnover = raw.get('turnover')
    amount = raw_close * float(raw['volume']) if turnover in (None, '') else float(turnover)
    bar = ProviderBar(
        symbol, Market.US, day, o, h, l, c, float(adjusted['volume']),
        amount, True, False, False, False, LongbridgeProvider.name,
        PriceAdjustment(raw_ohlc, c / raw_close),
    )
    if not _valid(bar):
        raise ValueError('长桥日线无效')
    return bar


def _ohlc(row: dict) -> tuple[float, float, float, float]:
    return float(row['open']), float(row['high']), float(row['low']), float(row['close'])


def _wait_for_request_slot() -> None:
    global _next_request
    # 单进程内各同步任务共用节流，低于历史 K 线接口的 30 秒 60 次。
    with _REQUEST_LOCK:
        time.sleep(max(0, _next_request - time.monotonic()))
        _next_request = time.monotonic() + 0.55


_QUOTE_LOCK = threading.Lock()
_next_quote = 0.0


def _wait_for_quote_slot() -> None:
    global _next_quote
    with _QUOTE_LOCK:
        time.sleep(max(0, _next_quote - time.monotonic()))
        _next_quote = time.monotonic() + .21
