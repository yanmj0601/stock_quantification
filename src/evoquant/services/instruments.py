from __future__ import annotations

from dataclasses import dataclass
import logging

from evoquant.providers.sina_names import SinaNameProvider, has_chinese

from evoquant.services.security_lifecycle import protect_archives
from evoquant.domain import Market, utc_now
from evoquant.storage import PostgreSQLStore
from evoquant.services.universe_history import record_observation


@dataclass(frozen=True)
class InstrumentRecord:
    symbol: str
    market: Market
    name: str
    name_zh: str
    exchange: str
    currency: str
    sector: str
    index_membership: str
    tradable: bool
    lot_size: int


class InstrumentMaster:
    def __init__(self, store: PostgreSQLStore):
        self.store = store

    def replace_universe(self, market: Market, instruments: list[InstrumentRecord]) -> None:
        self.upsert_many(instruments, replace_market=market)
        self.refresh_chinese_names(market, [item.symbol for item in instruments])

    def upsert_many(self, instruments: list[InstrumentRecord], *, replace_market: Market | None = None) -> None:
        if replace_market is not None:
            if not instruments or any(item.market is not replace_market for item in instruments):
                raise ValueError('成分名单为空或市场不一致，保留原股票池')
            if len({item.symbol for item in instruments}) != len(instruments):
                raise ValueError('成分名单代码重复，保留原股票池')
        with self.store.connection() as conn:
            if replace_market is None and any(item.market is Market.US for item in instruments):
                conn.execute("SELECT pg_advisory_xact_lock(hashtext('evoquant:universe:US'))")
            if replace_market is not None:
                # 锁定同一市场的全量替换，避免并行刷新留下两个批次的并集。
                conn.execute("SELECT pg_advisory_xact_lock(hashtext(?))",
                             (f'evoquant:universe:{replace_market.value}',))
            now = utc_now().isoformat()
            if replace_market is not None:
                record_observation(conn, replace_market, now, before=True)
                conn.execute('''UPDATE instruments i SET tradable=CASE WHEN EXISTS
                    (SELECT 1 FROM manual_instruments m WHERE m.market=i.market AND m.symbol=i.symbol AND m.active=1)
                    THEN 1 ELSE 0 END, index_membership=''
                    WHERE market=?''', (replace_market.value,))
            conn.executemany(
                """
                INSERT INTO instruments (
                    symbol, market, name, name_zh, exchange, currency, sector,
                    index_membership, tradable, lot_size, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, market) DO UPDATE SET
                    name = excluded.name,
                    name_zh = CASE WHEN instruments.market='US'
                        AND instruments.name_zh <> '' AND excluded.name_zh !~ '[一-鿿]'
                        THEN instruments.name_zh ELSE excluded.name_zh END,
                    exchange = excluded.exchange,
                    currency = excluded.currency,
                    sector = excluded.sector,
                    index_membership = excluded.index_membership,
                    tradable = excluded.tradable,
                    lot_size = excluded.lot_size,
                    updated_at = excluded.updated_at
                """,
                [
                    (
                        item.symbol,
                        item.market.value,
                        item.name,
                        item.name_zh,
                        item.exchange,
                        item.currency,
                        item.sector,
                        item.index_membership,
                        1 if item.tradable else 0,
                        item.lot_size,
                        now,
                    )
                    for item in instruments
                ],
            )
            if any(item.market is Market.US for item in instruments):
                protect_archives(conn)
            if replace_market is not None:
                if replace_market is Market.US:
                    conn.execute('''INSERT INTO benchmark_bars SELECT * FROM market_bars
                        WHERE market='US' AND symbol='SPY' ON CONFLICT(symbol,market,session) DO NOTHING''')
                # 离池仅取消当期成分资格。历史主档、日线和复权信息继续供回放使用。
                record_observation(conn, replace_market, now, before=False)

    def refresh_chinese_names(self, market: Market, symbols: list[str]) -> None:
        if market is not Market.US or not symbols:
            return
        requested = set(symbols)
        with self.store.connection() as conn:
            protected = {row['symbol'] for row in conn.execute("""SELECT i.symbol
                FROM instruments i JOIN manual_instruments m ON m.symbol=i.symbol AND m.market=i.market
                WHERE i.market='US' AND m.active=1 AND i.name_zh<>''
                    AND i.name_zh=i.name AND i.name_zh<>i.symbol""").fetchall()}
        missing = [row.symbol for row in self.list_by_market(market)
                   if row.symbol in requested and row.symbol not in protected
                   and row.tradable and not has_chinese(row.name_zh)]
        if not missing:
            return
        try:
            names = SinaNameProvider().fetch_names(missing)
        except Exception:
            logging.getLogger(__name__).warning('新浪中文名称补齐失败，保留现有名称并继续行情任务')
            return
        now = utc_now().isoformat()
        with self.store.connection() as conn:
            conn.executemany("""UPDATE instruments SET name_zh=?, updated_at=?
                WHERE market='US' AND symbol=? AND name_zh !~ '[一-鿿]'""",
                [(name.strip(), now, symbol) for symbol, name in names.items()
                 if symbol in missing and isinstance(name, str) and 0 < len(name.strip()) <= 120])

    def list_by_market(self, market: Market, *, include_inactive: bool = False) -> list[InstrumentRecord]:
        """默认只查当前可交易池，历史核对可显式包含离池主档。"""
        with self.store.connection() as conn:
            rows = conn.execute(
                """
                SELECT symbol, market, name, name_zh, exchange, currency, sector,
                       index_membership, tradable, lot_size
                FROM instruments
                WHERE market = ? AND (tradable = 1 OR ?)
                ORDER BY symbol ASC
                """,
                (market.value, include_inactive),
            ).fetchall()
        return [
            InstrumentRecord(
                symbol=row["symbol"],
                market=Market(row["market"]),
                name=row["name"],
                name_zh=row["name_zh"],
                exchange=row["exchange"],
                currency=row["currency"],
                sector=row["sector"],
                index_membership=row["index_membership"],
                tradable=bool(row["tradable"]),
                lot_size=int(row["lot_size"]),
            )
            for row in rows
        ]
