from __future__ import annotations

import hashlib
import logging
import math
import os
import threading
import time
from datetime import date
from email.utils import parsedate_to_datetime
from typing import Any, Callable

from evoquant.domain import Market
from evoquant.providers.base import PriceAdjustment, ProviderBar, ProviderInstrument
from evoquant.providers.yahoo import YahooFinanceProvider

_COOLDOWN_LOCK = threading.Lock()
_RESUME_AT: dict[tuple[bytes, str], float] = {}
_MONTHLY_LIMIT = 'Tiingo月度标的额度已满'


def _defer_requests(account: bytes, seconds: float, symbol: str = '') -> None:
    """并行任务收到不同限流时刻时，遵守较晚的恢复时间。"""
    with _COOLDOWN_LOCK:
        now = time.monotonic()
        for key in [key for key, until in _RESUME_AT.items() if until <= now]:
            del _RESUME_AT[key]
        scope = (account, symbol)
        _RESUME_AT[scope] = max(_RESUME_AT.get(scope, 0), now + seconds)


class TiingoProvider:
    name = "tiingo"

    def __init__(
        self,
        api_key: str | None = None,
        *,
        request_delay_seconds: float | None = None,
        retry_backoff_seconds: float | None = None,
        max_retries: int | None = None,
        sleep: Callable[[float], None] = time.sleep,
        proxy: str | None = None,
        allow_missing_key: bool = False,
    ):
        self.api_key = api_key or os.environ.get("TIINGO_API_KEY", "")
        self.proxy = proxy
        if not self.api_key and not allow_missing_key:
            raise RuntimeError("TIINGO_API_KEY is required for Tiingo market data")
        self.request_delay_seconds = _float_env(
            "TIINGO_REQUEST_DELAY_SECONDS",
            request_delay_seconds,
            default=0.0,
        )
        self.retry_backoff_seconds = _float_env(
            "TIINGO_RETRY_BACKOFF_SECONDS",
            retry_backoff_seconds,
            default=5.0,
        )
        self.max_retries = _int_env("TIINGO_MAX_RETRIES", max_retries, default=2)
        self.sleep = sleep
        self.failures: dict[str, str] = {}

    def sync_instruments(self, index_id: str) -> list[ProviderInstrument]:
        return YahooFinanceProvider().sync_instruments(index_id)

    def sync_bars(
        self,
        symbols: list[str],
        market: Market,
        start: date,
        end: date,
        timeframe: str = "1d",
    ) -> list[ProviderBar]:
        self.failures = {}
        if not self.api_key:
            self.failures = dict.fromkeys(symbols, 'Tiingo未配置鉴权密钥')
            return []
        if market is not Market.US:
            raise ValueError("TiingoProvider only supports US market bars")
        if timeframe != "1d":
            raise ValueError("TiingoProvider only supports daily bars in v2")
        try:
            import requests
        except ImportError as exc:
            raise RuntimeError("requests is required for Tiingo bar sync") from exc

        bars: list[ProviderBar] = []
        # 每次调度都会重建适配器，只按密钥摘要共享进程内的限流期限。
        account = hashlib.sha256(self.api_key.encode()).digest()
        for symbol in symbols:
            with _COOLDOWN_LOCK:
                now = time.monotonic()
                limited = now < _RESUME_AT.get((account, ''), 0)
                rejected = now < _RESUME_AT.get((account, symbol), 0)
            if rejected:
                self.failures[symbol] = _MONTHLY_LIMIT
                continue
            if limited:
                self.failures[symbol] = 'Tiingo频率受限（HTTP 429）'
                continue
            try:
                rows = self._request_symbol_prices(requests, symbol, start, end)
            except Exception as exc:
                # 保留受控分类，禁止将请求头、代理和供应商响应写入任务。
                response = getattr(exc, 'response', None)
                status = getattr(response, 'status_code', None)
                if status == 429:
                    _defer_requests(account, max(60, _retry_after_seconds(response, 60)))
                    reason = 'Tiingo频率受限（HTTP 429）'
                elif status in (401, 403):
                    reason = f'Tiingo鉴权或权限不足（HTTP {status}）'
                elif isinstance(exc, requests.Timeout):
                    reason = 'Tiingo请求超时'
                else:
                    reason = f'Tiingo请求失败（HTTP {status}）' if isinstance(status, int) else 'Tiingo请求失败'
                self.failures[symbol] = reason
                logging.getLogger(__name__).warning('行情请求失败，股票=%s，原因=%s', symbol, reason)
                continue
            # 部分月度额度错误以 HTTP 200 返回。仅暂停明确拒绝的股票，保留已有标的。
            if not isinstance(rows, list):
                detail = str(rows.get('detail', '')).lower() if isinstance(rows, dict) else ''
                if all(word in detail for word in ('month', 'symbol', 'limit')):
                    _defer_requests(account, 3600, symbol)
                    self.failures[symbol] = _MONTHLY_LIMIT
                else:
                    self.failures[symbol] = 'Tiingo行情响应无效'
                continue
            for row in rows:
                bar = _row_to_bar(symbol, row)
                if bar is not None:
                    bars.append(bar)
            if self.request_delay_seconds > 0:
                self.sleep(self.request_delay_seconds)
        return bars

    def _request_symbol_prices(self, requests, symbol: str, start: date, end: date):
        for attempt in range(self.max_retries + 1):
            response = requests.get(
                f"https://api.tiingo.com/tiingo/daily/{symbol.lower()}/prices",
                headers={
                    "Authorization": f"Token {self.api_key}",
                    "Content-Type": "application/json",
                },
                params={
                    "startDate": start.isoformat(),
                    "endDate": end.isoformat(),
                    "resampleFreq": "daily",
                },
                timeout=20,
                **({"proxies": {"http": self.proxy, "https": self.proxy}} if self.proxy else {}),
            )
            if getattr(response, "status_code", None) == 429 and attempt < self.max_retries:
                delay = _retry_after_seconds(response, self.retry_backoff_seconds)
                if 0 <= delay <= 30:
                    self.sleep(delay)
                    continue
            response.raise_for_status()
            return response.json()
        return []


def _row_to_bar(symbol: str, row: dict[str, Any]) -> ProviderBar | None:
    try:
        session = date.fromisoformat(str(row["date"])[:10])
        open_price = _float(row.get("adjOpen", row.get("open")))
        high = _float(row.get("adjHigh", row.get("high")))
        low = _float(row.get("adjLow", row.get("low")))
        close = _float(row.get("adjClose", row.get("close")))
        volume = _float(row.get("adjVolume", row.get("volume")))
    except (KeyError, TypeError, ValueError):
        return None
    original = tuple(row.get(key) for key in ("open", "high", "low", "close"))
    adjustment = None
    if all(value is not None for value in original) and float(original[-1]) > 0:
        split = float(row.get("splitFactor") or 1)
        adjustment = PriceAdjustment(tuple(map(float, original)), close / float(original[-1]),
                                     float(row.get("divCash") or 0), split if split != 1 else 0)
    return ProviderBar(
        symbol=symbol,
        market=Market.US,
        session=session,
        open=open_price,
        high=high,
        low=low,
        close=close,
        volume=volume,
        amount=close * volume,
        adjusted=True,
        suspended=False,
        limit_up=False,
        limit_down=False,
        source=TiingoProvider.name,
        adjustment=adjustment,
    )


def _float(value: Any) -> float:
    if value is None:
        raise ValueError("missing numeric value")
    return float(value)


def _float_env(name: str, value: float | None, *, default: float) -> float:
    if value is not None:
        return float(value)
    raw = os.environ.get(name)
    return float(raw) if raw else default


def _int_env(name: str, value: int | None, *, default: int) -> int:
    if value is not None:
        return int(value)
    raw = os.environ.get(name)
    return int(raw) if raw else default


def _retry_after_seconds(response, default: float) -> float:
    retry_after = getattr(response, "headers", {}).get("Retry-After")
    try:
        delay = float(retry_after)
    except (TypeError, ValueError):
        if not isinstance(retry_after, str):
            return default
        try:
            until = parsedate_to_datetime(retry_after)
            if until.tzinfo is None:
                return default
            delay = max(0.0, until.timestamp() - time.time())
        except (TypeError, ValueError, OverflowError, OSError):
            return default
    return delay if math.isfinite(delay) and delay >= 0 else default
