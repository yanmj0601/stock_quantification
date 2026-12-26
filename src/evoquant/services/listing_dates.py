"""上市日期缓存；读取概况时不访问第三方数据源。"""
from datetime import date, timedelta
import logging

from evoquant.domain import Market, utc_now
from evoquant.storage import PostgreSQLStore

logger = logging.getLogger(__name__)


class ListingDateService:
    def __init__(self, store: PostgreSQLStore):
        self.store = store

    def refresh(self, market: Market, symbols: list[str], provider, *, force: bool = False) -> None:
        if not symbols or not hasattr(provider, 'listing_dates'):
            return
        now = utc_now()
        with self.store.connection() as conn:
            cached = {row['symbol']: row for row in conn.execute(
                'SELECT symbol,listing_date,checked_at FROM instrument_listing_dates WHERE market=?',
                (market.value,)).fetchall()}
        requested = []
        for symbol in dict.fromkeys(symbols):
            row = cached.get(symbol)
            lifetime = timedelta(days=30 if row and row['listing_date'] else 1)
            if force or row is None or row['checked_at'] < (now - lifetime).isoformat():
                requested.append(symbol)
        if not requested:
            return
        try:
            dates = provider.listing_dates(requested)
        except Exception:
            logger.warning('上市日期补齐失败，market=%s，股票数=%d', market.value, len(requested))
            dates = {}
        source = 'baostock:ipoDate' if market is Market.CN else 'yahoo:firstTradeDate'
        records = []
        for symbol in requested:
            listed = dates.get(symbol)
            if not isinstance(listed, date) or not date(1800, 1, 1) <= listed <= now.date():
                listed = None
            records.append((market.value, symbol, listed.isoformat() if listed else None, source, now.isoformat()))
        with self.store.connection() as conn:
            conn.executemany('''INSERT INTO instrument_listing_dates(market,symbol,listing_date,source,checked_at)
                VALUES (?,?,?,?,?) ON CONFLICT(market,symbol) DO UPDATE SET
                listing_date=COALESCE(excluded.listing_date,instrument_listing_dates.listing_date),
                source=CASE WHEN excluded.listing_date IS NOT NULL THEN excluded.source ELSE instrument_listing_dates.source END,
                checked_at=excluded.checked_at''', records)
