"""手动关注关系独立于指数身份，取消关注时保留历史行情。"""
from datetime import date, timedelta
import re

from evoquant.services.security_lifecycle import eligible
from evoquant.domain import Market, utc_now
from evoquant.providers.base import MarketDataProvider
from evoquant.providers.failover import _valid
from evoquant.services.market_data import MarketDataService, closed_daily_end
from evoquant.services.instruments import InstrumentMaster
from evoquant.storage import PostgresConnectionWrapper, PostgreSQLStore


def normalize_symbol(market: Market, symbol: str) -> str:
    symbol = symbol.strip().upper()
    if market is Market.US:
        symbol = symbol.replace('.', '-')
        if re.fullmatch(r'[A-Z]{1,10}(?:-[A-Z]{1,2})?', symbol):
            return symbol
    elif market is Market.CN:
        if re.fullmatch(r'(?:60[0-9]{4}|688[0-9]{3}|00[0-3][0-9]{3}|30[01][0-9]{3})', symbol):
            return symbol
    raise ValueError('请输入有效的美股代码或六位沪深 A 股代码')


def _lock_pool(conn: PostgresConnectionWrapper, market: Market) -> None:
    # 与指数换池共用事务锁，避免自选已生效却被并发刷新移出股票池。
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(?))", (f'evoquant:universe:{market.value}',))


def _mark_manual(conn: PostgresConnectionWrapper, market: Market, symbol: str, now: str) -> None:
    conn.execute("""INSERT INTO manual_instruments (symbol, market, active, updated_at)
                    VALUES (?, ?, 1, ?) ON CONFLICT(symbol,market)
                    DO UPDATE SET active=1, updated_at=excluded.updated_at""", (symbol, market.value, now))


class ManualInstrumentService:
    def __init__(self, store: PostgreSQLStore):
        self.store = store

    def add(self, market: Market, symbol: str, provider: MarketDataProvider, *,
            name: str = '', today: date | None = None) -> dict:
        symbol = normalize_symbol(market, symbol)
        with self.store.connection() as conn:
            _lock_pool(conn, market)
            if not eligible(conn, market, [symbol]):
                raise ValueError('旧证券已归档或隔离，请核对公司行动')
            current = conn.execute("""
                SELECT m.active FROM instruments i
                LEFT JOIN manual_instruments m USING (market, symbol)
                WHERE i.market=? AND i.symbol=? AND i.tradable=1
                """, (market.value, symbol)).fetchone()
            if current is not None:
                already_added = bool(current['active'])
                if not already_added:
                    _mark_manual(conn, market, symbol, utc_now().isoformat())
                return dict(market=market.value, symbol=symbol, is_manual=True, already_added=already_added)

        # 池外标的先校验行情，请求外部数据期间不占用股票池事务锁。
        today = closed_daily_end(market, today)
        start = today - timedelta(days=365 * 5)
        try:
            bars = provider.sync_bars([symbol], market, start, today)
        except Exception as exc:
            raise RuntimeError('行情源暂时不可用，请稍后重试') from exc
        if not bars or any(bar.symbol != symbol or bar.market is not market
                           or not start <= bar.session <= today or not _valid(bar) for bar in bars):
            raise ValueError('未获取到有效行情，请检查股票代码及所选市场后重试')

        # 使用已校验结果，避免为了初始化行情再次请求外部服务。
        class ValidatedProvider:
            name = provider.name

            def sync_bars(self, *args, **kwargs):
                return bars

            def __getattr__(self, key):
                return getattr(provider, key)

        sync = MarketDataService(self.store).sync_bars(ValidatedProvider(), [symbol], market, start, today)
        if sync.success_symbols != 1:
            raise ValueError('行情口径校验未通过，请稍后重试')
        now = utc_now().isoformat()
        with self.store.connection() as conn:
            _lock_pool(conn, market)
            if not eligible(conn, market, [symbol]):
                raise ValueError('旧证券已归档或隔离，请核对公司行动')
            conn.execute('''INSERT INTO instruments (symbol, market, name, name_zh, exchange,
                currency, sector, index_membership, tradable, lot_size, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, '', '', 1, ?, ?)
                ON CONFLICT(symbol, market) DO UPDATE SET tradable=1, updated_at=excluded.updated_at''',
                (symbol, market.value, name.strip() or symbol, name.strip(),
                 ('SH' if symbol.startswith('6') else 'SZ') if market is Market.CN else '',
                 'CNY' if market is Market.CN else 'USD', 100 if market is Market.CN else 1, now))
            _mark_manual(conn, market, symbol, now)
        InstrumentMaster(self.store).refresh_chinese_names(market, [symbol])
        return {'market': market.value, 'symbol': symbol, 'is_manual': True, 'already_added': False}

    def remove(self, market: Market, symbol: str) -> None:
        symbol = normalize_symbol(market, symbol)
        now = utc_now().isoformat()
        with self.store.connection() as conn:
            _lock_pool(conn, market)
            updated = conn.execute('''UPDATE manual_instruments SET active=0, updated_at=?
                WHERE market=? AND symbol=? AND active=1''', (now, market.value, symbol))
            if not updated.rowcount:
                raise KeyError(symbol)
            conn.execute('''UPDATE instruments SET tradable=0, updated_at=?
                WHERE market=? AND symbol=? AND index_membership='' ''', (now, market.value, symbol))
