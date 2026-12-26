"""基于交易所日历和上市日期的近五年日K完善度。"""
from bisect import bisect_left
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache

from evoquant.domain import Market


@lru_cache(maxsize=16)
def _schedule(market: Market, start: date, end: date) -> tuple:
    if end < start:
        return ()
    # 短区间可能只有一个交易日或全部休市，扩展查询后再裁剪。
    since = min(start, end - timedelta(days=15))
    if market is Market.CN:
        from .shanghai_calendar import shanghai_schedule
        schedule = shanghai_schedule(since, end)
    elif market is Market.US:
        import exchange_calendars as xcals
        schedule = xcals.get_calendar('XNYS', start=since, end=end).schedule
    else:
        raise ValueError(f"不支持 {market.value} 日线交易日历")
    return tuple((index.date(), close.to_pydatetime())
                 for index, close in schedule['close'].items() if index.date() >= start)


def session_close(market: Market, session: date) -> datetime | None:
    """返回交易所当日实际收盘时间（UTC），休市日没有收盘时间。"""
    rows = _schedule(market, session, session)
    return rows[0][1] if rows else None


def session_closes(market: Market, start: date, end: date) -> dict[date, datetime]:
    """按区间批量读取实际收盘时间，避免为历史逐日重新加载交易所日历。"""
    return dict(_schedule(market, start, end))


def market_sessions(market: Market, start: date, now: datetime) -> list[date]:
    """只纳入已经收盘的交易日，不以缓存末日代替最近交易日。"""
    return [session for session, close in _schedule(market, start, now.date()) if close <= now]


def latest_completed_session(market: Market, now: datetime) -> date | None:
    """按交易所实际收盘时间计算最近交易日，不回退到数据库缓存日期。"""
    if market not in (Market.US, Market.CN):
        raise ValueError(f"不支持 {market.value} 日线交易日历")
    utc = now.astimezone(timezone.utc)
    sessions = market_sessions(market, utc.date() - timedelta(days=30), utc)
    return sessions[-1] if sessions else None


def summarize_completeness(stocks: list[dict], sessions: list[date]) -> dict:
    sessions = sorted(set(sessions))
    calendar = set(sessions)
    counts = {99: 0, 95: 0, 90: 0}
    unknown = assessed = not_yet_listed = 0
    for stock in stocks:
        raw_listing = stock.get('listing_date')
        try:
            listed = date.fromisoformat(raw_listing) if isinstance(raw_listing, str) else raw_listing
        except ValueError:
            listed = None
        actual = stock.get('sessions', [])
        first = stock.get('first_session') or min(actual, default=None)
        if isinstance(first, str):
            first = date.fromisoformat(first)
        if listed is None or (first is not None and listed > first):
            unknown += 1
            continue
        if not sessions:
            continue
        expected = len(sessions) - bisect_left(sessions, listed)
        if expected == 0:
            not_yet_listed += 1
            continue
        assessed += 1
        present = stock.get('bar_count')
        if present is None:
            present = len({s for s in actual if s in calendar and s >= listed})
        # 整数比较，避免浮点误差把恰好99%的股票漏掉。
        for threshold in counts:
            if present * 100 >= expected * threshold:
                counts[threshold] += 1
    total = len(stocks)
    return {
        'calendar_available': bool(sessions),
        'window_start': sessions[0].isoformat() if sessions else None,
        'as_of_session': sessions[-1].isoformat() if sessions else None,
        'assessed_symbols': assessed,
        'unknown_listing_symbols': unknown,
        'not_yet_listed_symbols': not_yet_listed,
        'thresholds': [{'threshold': threshold / 100, 'symbols': count,
                        'ratio': count / total if total else 0} for threshold, count in counts.items()],
    }
