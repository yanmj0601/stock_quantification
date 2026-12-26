"""主源尝试两次，备用源按顺序只接收仍然失败的股票。"""
from datetime import date
import logging
import math
import re

from evoquant.domain import Market
from evoquant.providers.base import MarketDataProvider, ProviderBar

logger = logging.getLogger(__name__)

_NAMES = {'yfinance': 'Yahoo', 'longbridge': '长桥', 'tiingo': 'Tiingo', 'baostock': 'BaoStock'}


def provider_failure(provider: MarketDataProvider, symbol: str) -> str:
    """只接受适配器的简短中文诊断，禁止写入第三方原文、URL 或鉴权参数。"""
    reasons = getattr(provider, 'failures', None)
    reason = reasons.get(symbol) if isinstance(reasons, dict) else None
    if not isinstance(reason, str) or not reason:
        return ''
    if isinstance(provider, FailoverProvider):
        return reason
    name = _NAMES.get(provider.name, '行情源')
    detail = reason.removeprefix(name).strip()
    if not re.fullmatch(r'[\u4e00-\u9fff，、]{1,48}(?:（(?:HTTP [1-5]\d{2}|\d{6})）)?', detail):
        return name + '请求失败'
    return name + detail


class FailoverProvider:
    def __init__(self, primary: MarketDataProvider, backup: MarketDataProvider,
                 *additional_backups: MarketDataProvider):
        self.primary, self.backup = primary, backup
        self._sources = (primary, backup, *additional_backups)
        self.name = '+'.join(provider.name for provider in self._sources)
        self._selected: dict[str, int] = {}
        self._attempts: dict[str, list[str]] = {}
        self.failures: dict[str, str] = {}
        self.required_session: date | None = None

    def sync_instruments(self, index_id: str):
        return self.primary.sync_instruments(index_id)

    def listing_dates(self, symbols: list[str]) -> dict[str, date]:
        if hasattr(self.primary, 'listing_dates'):
            return self.primary.listing_dates(symbols)
        return {}

    def sync_bars(self, symbols: list[str], market: Market, start: date,
                  end: date, timeframe: str = '1d', *,
                  minimum_sessions: dict[str, date] | None = None) -> list[ProviderBar]:
        pending = list(dict.fromkeys(symbols))
        self.failures = {}
        # 增量同步按起始日分组请求，整段复权校验在所有分组返回后执行。
        for symbol in pending:
            self._selected.pop(symbol, None)
            self._attempts[symbol] = []
        result = []
        partial = {}
        for index in (0, *range(len(self._sources))):
            if not pending:
                break
            provider = self._sources[index]
            name = _NAMES.get(provider.name, '行情源')
            try:
                received = provider.sync_bars(pending, market, start, end, timeframe)
            except Exception:
                # 不输出第三方异常内容，避免 SDK 将鉴权参数写入日志。
                logger.warning('%s 行情请求失败，股票数=%d', name, len(pending))
                for symbol in pending:
                    self._attempts[symbol].append(name + '请求失败')
                continue
            grouped = {}
            for item in received:
                if item.symbol in pending and item.market is market and start <= item.session <= end:
                    grouped.setdefault(item.symbol, []).append(item)
            accepted = set()
            for symbol in pending:
                bars = grouped.get(symbol, [])
                # 某行有坏值时整只股票重试，避免把局部坏数据当作成功。
                if not bars:
                    reason = provider_failure(provider, symbol) or name + '未返回有效日线'
                elif not all(_valid(bar) for bar in bars) or len({bar.source for bar in bars}) != 1:
                    reason = name + '日线数据无效'
                elif minimum_sessions and not any(bar.session >= minimum_sessions[symbol] for bar in bars):
                    # 重叠日仅用于校验复权口径，没有新增日线时继续尝试下一来源。
                    reason = name + '未返回新增日线'
                elif self.required_session is not None and start <= self.required_session <= end and not any(
                    bar.session == self.required_session for bar in bars
                ):
                    partial.setdefault(symbol, (index, bars))
                    reason = name + '缺少目标交易日日线'
                else:
                    result.extend(bars)
                    accepted.add(symbol)
                    self._selected[symbol] = index
                    continue
                self._attempts[symbol].append(reason)
            pending = [symbol for symbol in pending if symbol not in accepted]
        for symbol in pending:
            self.failures[symbol] = '、'.join(dict.fromkeys(self._attempts[symbol]))
            if symbol in partial:
                self._selected[symbol], bars = partial[symbol]
                result.extend(bars)
        return result

    def refetch_selected(self, symbol: str, market: Market, start: date, end: date,
                         timeframe: str = '1d', *, required_dates: set[date] | None = None) -> list[ProviderBar]:
        """复权重取必须由单个源覆盖所有必需日期，不能拼接多个来源。"""
        for index in range(self._selected[symbol], len(self._sources)):
            provider = self._sources[index]
            name = _NAMES.get(provider.name, '行情源')
            try:
                rows = provider.sync_bars([symbol], market, start, end, timeframe)
            except Exception:
                self._attempts[symbol].append(name + '历史回取失败')
                continue
            bars = [bar for bar in rows if bar.symbol == symbol and bar.market is market
                    and start <= bar.session <= end and _valid(bar)]
            if not bars:
                reason = provider_failure(provider, symbol) or name + '历史回取失败'
            elif len({bar.source for bar in bars}) != 1:
                reason = name + '历史行情混用不同来源'
            elif required_dates and not required_dates.issubset({bar.session for bar in bars}):
                reason = name + '历史覆盖不完整'
            else:
                self._selected[symbol] = index
                self.failures.pop(symbol, None)
                return bars
            self._attempts[symbol].append(reason)
        self.failures[symbol] = '、'.join(dict.fromkeys(self._attempts[symbol]))
        return []


def _valid(bar: ProviderBar) -> bool:
    values = (bar.open, bar.high, bar.low, bar.close, bar.volume, bar.amount)
    tolerance = max(abs(value) for value in values[:4]) * 1e-12
    return (all(math.isfinite(value) for value in values)
            and min(bar.open, bar.high, bar.low, bar.close) > 0
            and bar.volume >= 0 and bar.amount >= 0
            and bar.low <= bar.high
            and bar.low - tolerance <= min(bar.open, bar.close)
            and max(bar.open, bar.close) <= bar.high + tolerance)
