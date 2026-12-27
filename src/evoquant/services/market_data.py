from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from evoquant.services.security_lifecycle import eligible
from evoquant.services.kline_completeness import latest_completed_session, session_close, session_closes
from evoquant.domain import Market, new_id, utc_now
from evoquant.providers.base import MarketDataProvider, ProviderBar
from evoquant.providers.failover import FailoverProvider, provider_failure
from evoquant.storage import PostgreSQLStore, dumps, loads


def closed_daily_end(market: Market, requested: date | None = None) -> date:
    """所有手工日线写入共享交易所收盘边界，显式日期只能缩短窗口。"""
    latest = latest_completed_session(market, utc_now())
    if latest is None:
        raise ValueError(f"无法确定 {market.value} 最近已收盘交易日")
    return latest if requested is None else min(requested, latest)


@dataclass(frozen=True)
class MarketBar:
    symbol: str
    market: Market
    session: date
    open: float
    high: float
    low: float
    close: float
    volume: float
    amount: float
    adjusted: bool
    suspended: bool
    limit_up: bool
    limit_down: bool
    source: str


@dataclass(frozen=True)
class SyncJob:
    id: str
    market: Market
    provider: str
    status: str
    started_at: str
    finished_at: str
    total_symbols: int
    success_symbols: int
    failed_symbols: int
    coverage: float
    failures: tuple[str, ...]
    message: str


@dataclass(frozen=True)
class QualitySummary:
    sync_job_id: str
    market: Market
    missing_bars: int
    duplicate_bars: int
    price_anomalies: int
    suspended_count: int
    limit_up_count: int
    limit_down_count: int


def _provider_to_market_bar(bar: ProviderBar) -> MarketBar:
    return MarketBar(
        symbol=bar.symbol,
        market=bar.market,
        session=bar.session,
        open=float(bar.open),
        high=float(bar.high),
        low=float(bar.low),
        close=float(bar.close),
        volume=float(bar.volume),
        amount=float(bar.amount),
        adjusted=bool(bar.adjusted),
        suspended=bool(bar.suspended),
        limit_up=bool(bar.limit_up),
        limit_down=bool(bar.limit_down),
        source=bar.source,
    )


def _bar_from_row(row) -> MarketBar:
    return MarketBar(
        symbol=row["symbol"],
        market=Market(row["market"]),
        session=date.fromisoformat(row["session"]),
        open=float(row["open"]),
        high=float(row["high"]),
        low=float(row["low"]),
        close=float(row["close"]),
        volume=float(row["volume"]),
        amount=float(row["amount"]),
        adjusted=bool(row["adjusted"]),
        suspended=bool(row["suspended"]),
        limit_up=bool(row["limit_up"]),
        limit_down=bool(row["limit_down"]),
        source=row["source"],
    )


def _is_price_anomaly(bar: MarketBar) -> bool:
    return (
        bar.open <= 0
        or bar.high <= 0
        or bar.low <= 0
        or bar.close <= 0
        or bar.volume < 0
        or bar.amount < 0
        or bar.low > bar.high
        or bar.open < bar.low
        or bar.open > bar.high
        or bar.close < bar.low
        or bar.close > bar.high
    )


def _baostock_requires_refresh(old: list, received: list[ProviderBar]) -> bool:
    """BaoStock 没有公司行动字段，至少核对缓存末日，重叠日价格有变则统一换基。"""
    prices = {row["session"]: row["close"] for row in old}
    incoming = {bar.session.isoformat(): bar.close for bar in received}
    return max(prices) not in incoming or any(
        price != prices[session] for session, price in incoming.items() if session in prices
    )


class MarketDataService:
    def __init__(self, store: PostgreSQLStore):
        self.store = store

    def sync_bars(
        self,
        provider: MarketDataProvider,
        symbols: list[str],
        market: Market,
        start: date,
        end: date,
        timeframe: str = "1d",
        *,
        starts_by_symbol: dict[str, date] | None = None,
        overlap_symbols: set[str] | None = None,
        before_write: Callable[[Any], None] | None = None,
    ) -> SyncJob:
        end = closed_daily_end(market, end)
        requested = list(dict.fromkeys(symbols))
        floors = {}
        if market in (Market.US, Market.CN):
            with self.store.connection() as conn:
                requested = eligible(conn, market, requested, end)
                if symbols and not requested:
                    raise ValueError('本次所选证券均已归档、隔离或全日停牌')
                # 部分供应商把母公司的历史复制到分拆后的代码，整段重取时也要截断。
                floors = {s: date.fromisoformat(row['effective_on']) for row in conn.execute(
                    """SELECT activated,effective_on FROM security_events
                       WHERE market='US' AND kind='spinoff'""").fetchall() for s in loads(row['activated'])} if market is Market.US else {}
        started_at = utc_now().isoformat()
        reasons: dict[str, str] = {}
        required = getattr(provider, 'required_session', None)
        cached_symbols: set[str] = set()

        def fetch(group: list[str], since: date) -> list[ProviderBar]:
            if isinstance(provider, FailoverProvider) and overlap_symbols:
                received = provider.sync_bars(group, market, since, end, timeframe,
                                              minimum_sessions=starts_by_symbol)
            else:
                received = provider.sync_bars(group, market, since, end, timeframe)
            # 适配器的诊断只对应本次请求，下一个分组会刷新它。
            for symbol in group:
                if reason := provider_failure(provider, symbol):
                    reasons[symbol] = reason
            return received

        if starts_by_symbol is None:
            provider_bars = fetch(requested, start) if requested and start <= end else []
        else:
            provider_bars = []
            groups: dict[date, list[str]] = {}
            for symbol in requested:
                since = starts_by_symbol[symbol]
                if overlap_symbols and symbol in overlap_symbols and since <= end:
                    since -= timedelta(days=1)
                groups.setdefault(since, []).append(symbol)
            for group_start, group in groups.items():
                if group_start > end:
                    # 缓存命中只计入覆盖，不重新写入，以免把历史盘中价标记为收盘后采集。
                    placeholders = ','.join('?' for _ in group)
                    with self.store.connection() as conn:
                        cached = conn.execute(f'''SELECT symbol, MAX(session) AS session
                            FROM market_bars WHERE market=? AND session<=? AND symbol IN ({placeholders})
                            GROUP BY symbol''', (market.value, end.isoformat(), *group)).fetchall()
                    for row in cached:
                        symbol, session = row['symbol'], date.fromisoformat(row['session'])
                        if session >= floors.get(symbol, date.min) and (required is None or session == required):
                            cached_symbols.add(symbol)
                else:
                    received = fetch(group, group_start)
                    # 只回传用于核对的旧日线时不能覆盖缓存或报增量成功。
                    advanced = {bar.symbol for bar in received if bar.symbol in group and bar.market is market
                                and starts_by_symbol[bar.symbol] <= bar.session <= end}
                    provider_bars.extend(bar for bar in received if bar.symbol in advanced)
        wanted = set(requested)
        provider_bars = [bar for bar in provider_bars
                         if bar.symbol in wanted and bar.market is market and bar.session <= end]
        unique = {}
        conflicts = set()
        for bar in provider_bars:
            key = (bar.symbol, bar.session)
            if key in unique and bar != unique[key]:
                conflicts.add(bar.symbol)
                reasons[bar.symbol] = '同日行情冲突'
            unique[key] = bar
        duplicates = len(provider_bars) - len(unique)
        provider_bars = [bar for bar in unique.values() if bar.symbol not in conflicts]
        provider_bars = self._consistent_sources(provider, provider_bars, requested, market, end, timeframe, reasons)
        provider_bars = [bar for bar in provider_bars if bar.symbol in wanted and bar.market is market
                         and floors.get(bar.symbol, date.min) <= bar.session <= end]
        bars = [_provider_to_market_bar(bar) for bar in provider_bars]
        returned_symbols = cached_symbols | {bar.symbol for bar in bars if required is None or bar.session == required}
        failures = tuple(
            f'{symbol}: {reasons[symbol]}' if symbol in reasons else symbol
            for symbol in requested if symbol not in returned_symbols
        )
        total_symbols = len(requested)
        failed_symbols = len(failures)
        success_symbols = total_symbols - failed_symbols
        coverage = round(success_symbols / total_symbols, 4) if total_symbols else 0.0
        status = 'success' if not failed_symbols else ('partial' if success_symbols else 'failed')
        now = utc_now().isoformat()
        job = SyncJob(
            id=new_id("sync"),
            market=market,
            provider=provider.name,
            status=status,
            started_at=started_at,
            finished_at=now,
            total_symbols=total_symbols,
            success_symbols=success_symbols,
            failed_symbols=failed_symbols,
            coverage=coverage,
            failures=failures,
            message=_sync_message(success_symbols, total_symbols, failures),
        )

        with self.store.connection() as conn:
            if before_write is not None:
                before_write(conn)
            if bars:
                # 外部拉取期间可能已归档，写入前在股票池锁下复核。
                conn.execute("SELECT pg_advisory_xact_lock(hashtext(?))", (f"evoquant:universe:{market.value}",))
                if eligible(conn, market, requested, end) != requested:
                    raise RuntimeError('证券状态已变化，取消本批写入')
            conn.executemany(
                """
                INSERT INTO market_bars (
                    symbol, market, session, open, high, low, close, volume,
                    amount, adjusted, suspended, limit_up, limit_down, source, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, market, session) DO UPDATE SET
                    open = excluded.open,
                    high = excluded.high,
                    low = excluded.low,
                    close = excluded.close,
                    volume = excluded.volume,
                    amount = excluded.amount,
                    adjusted = excluded.adjusted,
                    suspended = excluded.suspended,
                    limit_up = excluded.limit_up,
                    limit_down = excluded.limit_down,
                    source = excluded.source,
                    updated_at = excluded.updated_at
                """,
                [
                    (
                        bar.symbol,
                        bar.market.value,
                        bar.session.isoformat(),
                        bar.open,
                        bar.high,
                        bar.low,
                        bar.close,
                        bar.volume,
                        bar.amount,
                        1 if bar.adjusted else 0,
                        1 if bar.suspended else 0,
                        1 if bar.limit_up else 0,
                        1 if bar.limit_down else 0,
                        bar.source,
                        now,
                    )
                    for bar in bars
                ],
            )
            adjustments = [
                (bar.symbol, bar.market.value, bar.session.isoformat(), bar.source,
                 *bar.adjustment.original_ohlc, bar.adjustment.factor, bar.adjustment.cash_dividend,
                 bar.adjustment.split_ratio)
                for bar in provider_bars if isinstance(bar, ProviderBar) and bar.adjustment is not None
            ]
            if adjustments:
                conn.executemany("""INSERT INTO market_bar_adjustments (
                    symbol, market, session, source, original_open, original_high, original_low, original_close,
                    adjustment_factor, cash_dividend, split_ratio
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (symbol, market, session, source) DO UPDATE SET
                    original_open=excluded.original_open, original_high=excluded.original_high,
                    original_low=excluded.original_low, original_close=excluded.original_close,
                    adjustment_factor=excluded.adjustment_factor, cash_dividend=excluded.cash_dividend,
                    split_ratio=excluded.split_ratio""", adjustments)
            conn.execute(
                """
                INSERT INTO market_sync_jobs (
                    id, market, provider, status, started_at, finished_at,
                    total_symbols, success_symbols, failed_symbols, coverage, failures
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job.id,
                    job.market.value,
                    job.provider,
                    job.status,
                    started_at,
                    now,
                    job.total_symbols,
                    job.success_symbols,
                    job.failed_symbols,
                    job.coverage,
                    dumps(list(job.failures)),
                ),
            )
        self.quality_report(job.id, market, start, end, symbols=requested,
                            starts=starts_by_symbol, duplicates=duplicates, floors=floors)
        return job

    def _consistent_sources(self, provider, bars, requested, market, end, timeframe, reasons=None):
        if reasons is None:
            reasons = {}
        refresh_source = getattr(provider, 'refetch_selected', None)
        action_symbols = {
            bar.symbol for bar in bars if isinstance(bar, ProviderBar) and bar.adjustment
            and (bar.adjustment.cash_dividend or bar.adjustment.split_ratio)
        }
        inspected = {bar.symbol for bar in bars if isinstance(bar, ProviderBar)
                     and (refresh_source or bar.source in ('baostock', 'yfinance:ohlc-v2') or bar.symbol in action_symbols)}
        if not inspected:
            return bars
        refresh_source = refresh_source or (
            lambda symbol, market, start, end, timeframe: provider.sync_bars([symbol], market, start, end, timeframe)
        )
        placeholders = ','.join('?' for _ in inspected)
        with self.store.connection() as conn:
            cached = conn.execute(f'''SELECT symbol,session,source,close FROM market_bars
                WHERE market=? AND symbol IN ({placeholders})''', (market.value, *inspected)).fetchall()
            # 早期离线补齐曾把末日价格延续在旧复权基准上。即使来源名一样也要复查。
            yahoo = {b.symbol for b in bars if b.source == 'yfinance:ohlc-v2' and b.symbol in inspected}
            factors = dict(conn.execute('''SELECT i.symbol,a.adjustment_factor
                FROM unnest(?::text[]) i(symbol) CROSS JOIN LATERAL (
                    SELECT adjustment_factor FROM market_bar_adjustments
                    WHERE market='US' AND symbol=i.symbol AND source='yfinance:ohlc-v2'
                    ORDER BY session DESC LIMIT 1) a WHERE a.adjustment_factor>1.00001''',
                (list(yahoo),)).fetchall()) if yahoo and market == Market.US else {}
        history = {}
        for row in cached:
            history.setdefault(row['symbol'], []).append(row)
        grouped = {}
        for bar in bars:
            grouped.setdefault(bar.symbol, []).append(bar)
        result = []
        for symbol, received in grouped.items():
            old = history.get(symbol, [])
            incoming_sources = {bar.source for bar in received}
            # 长桥新日线不直接返回公司行动；增量写入前对齐整段前复权行情。
            longbridge_refresh = any(
                isinstance(bar, ProviderBar) and bar.source == 'longbridge' for bar in received
            )
            last = max(received, key=lambda b: b.session)
            scale_changed = (symbol in factors and last.source == 'yfinance:ohlc-v2'
                             and last.adjustment and abs(last.adjustment.factor / factors[symbol] - 1) > .00001)
            if old and (symbol in action_symbols or longbridge_refresh or scale_changed
                        or {row['source'] for row in old} != incoming_sources
                        or ('baostock' in incoming_sources and _baostock_requires_refresh(old, received))):
                # 公司行动或换源时对齐整段行情，覆盖齐全后才在同一事务更新。
                dates = {date.fromisoformat(row['session']) for row in old}
                incoming = {bar.session for bar in received}
                if max(dates) > end:
                    # 不能越过收盘边界去对齐未来数据，也不能只改老序列的一部分。
                    reasons[symbol] = '历史覆盖不完整'
                    continue
                required_dates = dates | incoming
                required = getattr(provider, 'required_session', None)
                if required is not None:
                    required_dates.add(required)
                if required_dates.issubset(incoming) and len(incoming_sources) == 1:
                    result.extend(received)
                    continue
                options = {'required_dates': required_dates} if isinstance(provider, FailoverProvider) else {}
                try:
                    replacement = refresh_source(symbol, market,
                        min(required_dates), end, timeframe, **options)
                except Exception:
                    reasons[symbol] = '历史回取失败'
                    continue
                if (not required_dates.issubset({bar.session for bar in replacement})
                        or len({bar.source for bar in replacement}) != 1):
                    reasons[symbol] = provider_failure(provider, symbol) or '历史覆盖不完整'
                    continue
                received = replacement
            result.extend(received)
        return result

    def incremental_sync(
        self,
        provider: MarketDataProvider,
        symbols: list[str],
        market: Market,
        end: date,
        timeframe: str = "1d",
        *,
        before_write: Callable[[Any], None] | None = None,
    ) -> SyncJob:
        end = closed_daily_end(market, end)
        close = session_close(market, end)
        requested = list(dict.fromkeys(symbols))
        latest: dict[str, date] = {}
        overlap_symbols: set[str] = set()
        with self.store.connection() as conn:
            for offset in range(0, len(requested), 500):
                chunk = requested[offset:offset + 500]
                placeholders = ','.join('?' for _ in chunk)
                # 旧版本可能在收盘前写入目标日的临时价格，须重新下载这一天。
                rows = conn.execute(f'''SELECT DISTINCT ON (symbol) symbol,session,source
                    FROM market_bars WHERE market=? AND symbol IN ({placeholders}) AND session<=?
                      AND (session<>? OR ?::timestamptz IS NULL OR updated_at::timestamptz>=?)
                    ORDER BY symbol, session DESC''', (market.value, *chunk, end.isoformat(),
                                                      end.isoformat(), close, close)).fetchall()
                latest.update({row['symbol']: date.fromisoformat(row['session']) for row in rows})
                overlap_symbols.update(row['symbol'] for row in rows if row['source'] == 'baostock')
        starts = {symbol: latest[symbol] + timedelta(days=1) if symbol in latest
                  else end - timedelta(days=365 * 5) for symbol in requested}
        if market in {Market.US, Market.CN}:
            for symbol in requested:
                if symbol in latest:
                    span = (end - starts[symbol]).days
                    if 0 <= span <= 1 and all((starts[symbol] + timedelta(days=offset)).weekday() >= 5
                                              for offset in range(span + 1)):
                        starts[symbol] = end + timedelta(days=1)
        start = min(starts.values(), default=end)
        return self.sync_bars(provider, requested, market, start, end, timeframe,
                              starts_by_symbol=starts, overlap_symbols=overlap_symbols, before_write=before_write)

    def latest_session(self, market: Market, symbols: list[str]) -> date | None:
        if not symbols:
            return None
        chunk_size = 500
        latest_dates = []
        with self.store.connection() as conn:
            for k in range(0, len(symbols), chunk_size):
                chunk = symbols[k : k + chunk_size]
                placeholders = ",".join("?" for _ in chunk)
                row = conn.execute(
                    f"""
                    SELECT MAX(session) AS latest_session
                    FROM market_bars
                    WHERE market = ? AND symbol IN ({placeholders})
                    """,
                    (market.value, *chunk),
                ).fetchone()
                if row and row["latest_session"]:
                    latest_dates.append(date.fromisoformat(row["latest_session"]))
        return max(latest_dates) if latest_dates else None

    def list_bars(
        self, market: Market, symbols: list[str], start: date, end: date
    ) -> list[MarketBar]:
        if not symbols:
            return []
        chunk_size = 500
        rows = []
        with self.store.connection() as conn:
            for k in range(0, len(symbols), chunk_size):
                chunk = symbols[k : k + chunk_size]
                placeholders = ",".join("?" for _ in chunk)
                chunk_rows = conn.execute(
                    f"""
                    SELECT symbol, market, session, open, high, low, close, volume,
                           amount, adjusted, suspended, limit_up, limit_down, source
                    FROM market_bars
                    WHERE market = ?
                      AND symbol IN ({placeholders})
                      AND session >= ?
                      AND session <= ?
                    ORDER BY symbol ASC, session ASC
                    """,
                    (market.value, *chunk, start.isoformat(), end.isoformat()),
                ).fetchall()
                rows.extend(chunk_rows)
        return [_bar_from_row(row) for row in rows]

    def quality_report(
        self, sync_job_id: str, market: Market, start: date, end: date,
        *, symbols: list[str] | None = None, starts: dict[str, date] | None = None,
        duplicates: int = 0, floors: dict[str, date] | None = None,
    ) -> QualitySummary:
        symbol_filter = ''
        parameters = [market.value, start.isoformat(), end.isoformat()]
        if symbols is not None:
            symbol_filter = (' AND symbol IN (' + ','.join('?' for _ in symbols) + ')') if symbols else ' AND FALSE'
            parameters.extend(symbols)
        with self.store.connection() as conn:
            rows = conn.execute(
                f"""
                SELECT symbol, market, session, open, high, low, close, volume,
                       amount, adjusted, suspended, limit_up, limit_down, source
                FROM market_bars
                WHERE market = ? AND session >= ? AND session <= ?{symbol_filter}
                """,
                tuple(parameters),
            ).fetchall()
            listed = {row['symbol']: date.fromisoformat(row['listing_date'])
                      for row in conn.execute(
                          "SELECT symbol,listing_date FROM instrument_listing_dates "
                          "WHERE market=? AND symbol=ANY(?) AND listing_date IS NOT NULL",
                          (market.value, symbols if symbols is not None else list({r['symbol'] for r in rows})),
                      ).fetchall()}
        bars = [_bar_from_row(row) for row in rows]
        # 按交易日、逐股增量起点和已知上市下界计算。历史无停牌证据时记录为待核缺口。
        sessions = set(session_closes(market, start, end))
        present = {(bar.symbol, bar.session) for bar in bars}
        targets = set(symbols) if symbols is not None else {bar.symbol for bar in bars}
        missing = 0
        for symbol in targets:
            first = max((starts or {}).get(symbol, start), listed.get(symbol, start),
                        (floors or {}).get(symbol, start))
            missing += sum(day >= first and (symbol, day) not in present for day in sessions)
        summary = QualitySummary(
            sync_job_id=sync_job_id,
            market=market,
            missing_bars=missing,
            duplicate_bars=duplicates,
            price_anomalies=sum(1 for bar in bars if _is_price_anomaly(bar)),
            suspended_count=sum(1 for bar in bars if bar.suspended),
            limit_up_count=sum(1 for bar in bars if bar.limit_up),
            limit_down_count=sum(1 for bar in bars if bar.limit_down),
        )
        with self.store.connection() as conn:
            conn.execute(
                """
                INSERT INTO market_quality_reports (
                    id, sync_job_id, market, missing_bars, duplicate_bars,
                    price_anomalies, suspended_count, limit_up_count,
                    limit_down_count, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_id("qr"),
                    summary.sync_job_id,
                    summary.market.value,
                    summary.missing_bars,
                    summary.duplicate_bars,
                    summary.price_anomalies,
                    summary.suspended_count,
                    summary.limit_up_count,
                    summary.limit_down_count,
                    utc_now().isoformat(),
                ),
            )
        return summary

    def list_sync_job_summaries(self, limit: int = 50) -> list[dict]:
        with self.store.connection() as conn:
            rows = conn.execute("""
                SELECT id, market, provider, status, total_symbols, success_symbols,
                       failed_symbols, coverage, started_at, finished_at,
                       concat_ws(', ', failures::json ->> 0, failures::json ->> 1,
                           failures::json ->> 2, failures::json ->> 3, failures::json ->> 4) AS failure_preview
                FROM market_sync_jobs ORDER BY started_at DESC, id DESC LIMIT ?
            """, (limit,)).fetchall()
        items = [dict(row) for row in rows]
        for item in items:
            preview = item.pop("failure_preview")
            item["message"] = f"{item['success_symbols']}/{item['total_symbols']} symbols synced"
            if item["failed_symbols"]:
                item["message"] += f"; failures: {preview}" + ("..." if item["failed_symbols"] > 5 else "")
        return items

    def list_sync_jobs(self) -> list[SyncJob]:
        with self.store.connection() as conn:
            rows = conn.execute(
                """
                SELECT id, market, provider, status, total_symbols, success_symbols,
                       failed_symbols, coverage, failures, started_at, finished_at
                FROM market_sync_jobs
                ORDER BY started_at DESC
                """
            ).fetchall()
        return [
            SyncJob(
                id=row["id"],
                market=Market(row["market"]),
                provider=row["provider"],
                status=row["status"],
                started_at=row["started_at"],
                finished_at=row["finished_at"] or "",
                total_symbols=int(row["total_symbols"]),
                success_symbols=int(row["success_symbols"]),
                failed_symbols=int(row["failed_symbols"]),
                coverage=float(row["coverage"]),
                failures=tuple(loads(row["failures"])),
                message=_sync_message(
                    int(row["success_symbols"]),
                    int(row["total_symbols"]),
                    tuple(loads(row["failures"])),
                ),
            )
            for row in rows
        ]


def _sync_message(success_symbols: int, total_symbols: int, failures: tuple[str, ...]) -> str:
    base = f"{success_symbols}/{total_symbols} symbols synced"
    if not failures:
        return base
    preview = ", ".join(failures[:5])
    suffix = "..." if len(failures) > 5 else ""
    return f"{base}; failures: {preview}{suffix}"
