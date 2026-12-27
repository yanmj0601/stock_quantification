"""当前数据概况，不返回历史任务列表。"""
from datetime import datetime, timedelta, timezone
import logging
from threading import Lock, Thread
from time import monotonic

from evoquant.domain import Market
from evoquant.services.kline_completeness import market_sessions, summarize_completeness
from evoquant.storage import PostgresConnectionWrapper, PostgreSQLStore, loads


def has_recent_progress(updated_at: str) -> bool:
    """旧进程遗留且24小时无心跳的任务不阻断新的更新。"""
    try:
        updated = datetime.fromisoformat(updated_at)
        if updated.tzinfo is None:
            updated = updated.replace(tzinfo=timezone.utc)
        return updated >= datetime.now(timezone.utc) - timedelta(hours=24)
    except (ValueError, TypeError):
        return False


def _archive_summary(conn: PostgresConnectionWrapper) -> dict | None:
    """仅聚合最近一次复核名单的元数据，不扫描逐日日线。"""
    row = conn.execute("""SELECT p.session, count(*) AS total,
        count(*) FILTER (WHERE a.state='ready') AS complete,
        count(*) FILTER (WHERE a.state='ready' AND a.start_on::date =
            (a.target::date - INTERVAL '10 years')::date) AS decade,
        count(*) FILTER (WHERE a.state='partial') AS partial,
        count(*) FILTER (WHERE a.state='review') AS review,
        count(*) FILTER (WHERE a.state='retry') AS retry,
        count(*) FILTER (WHERE a.security_id IS NULL) AS pending,
        coalesce(sum(a.bar_count),0) AS bars,max(a.checked_at) AS checked_at,
        coalesce((SELECT enabled=1 FROM schedule_configs WHERE market='US'),false) AS enabled
        FROM us_pool_snapshots p JOIN us_pool_entries e ON p.id=e.snapshot_id
        LEFT JOIN us_archive_state a ON a.security_id=e.security_id AND a.symbol=e.symbol AND a.cik=e.cik
        WHERE p.id=(SELECT id FROM us_pool_snapshots WHERE phase='final' ORDER BY session DESC LIMIT 1)
            AND e.member AND e.reason='' GROUP BY p.session""").fetchone()
    return dict(row) if row else None


def _pool_summary(conn: PostgresConnectionWrapper) -> dict | None:
    latest = conn.execute('''SELECT * FROM us_pool_snapshots ORDER BY session DESC,phase DESC LIMIT 1''').fetchone()
    if not latest:
        return None
    counts = conn.execute("""SELECT count(*) AS expected,
        count(*) FILTER(WHERE h.state='ok') AS checked, count(*) FILTER(WHERE h.state='failed') AS failed,
        coalesce(sum((h.detail::jsonb->>'gaps')::int),0) AS gaps
        FROM us_pool_entries e LEFT JOIN us_history_state h ON e.security_id=h.security_id
        AND h.session=? AND h.phase=? WHERE e.snapshot_id=? AND e.member AND e.reason=''""",
        (latest['session'], latest['phase'], latest['id'])).fetchone()
    return {**loads(latest['summary']), **dict(counts),
            **{k: latest[k] for k in ('session', 'phase', 'known_at', 'effective_on')}}


class DataOverviewService:
    def __init__(self, store: PostgreSQLStore):
        self.store = store
        self._lock = Lock()
        self._refreshing = False
        self._cache: tuple[float, dict] | None = None

    def overview(self) -> dict:
        from evoquant.services.task_runs import TaskRunService

        now = datetime.now(timezone.utc)
        with self._lock:
            if self._cache is None:
                result = self._statistics(now)
                self._cache = (monotonic() + 30, result)
            elif monotonic() >= self._cache[0] and not self._refreshing:
                self._refreshing = True
                Thread(target=self._refresh_background, args=(now,), daemon=True).start()
            result = self._cache[1]

        with self.store.connection() as conn:
            TaskRunService(self.store)._recover(conn)
            active = conn.execute('''SELECT DISTINCT ON (market) id, market, mode, status,
                total_symbols, completed_symbols, success_symbols, failed_symbols, progress, updated_at
                FROM bar_sync_jobs WHERE status IN ('queued','running') AND updated_at>=?
                ORDER BY market, created_at DESC, id DESC''',
                ((now - timedelta(hours=24)).isoformat(),)).fetchall()
            archive = _archive_summary(conn) if result['markets'] else None
        active_by_market = {row['market']: dict(row) for row in active}
        return {**result, 'archive': archive, 'markets': [
            {**row, 'active_job': active_by_market.get(row['market'])} for row in result['markets']
        ]}

    def _refresh_background(self, now: datetime) -> None:
        try:
            result = self._statistics(now)
            with self._lock:
                self._cache = (monotonic() + 30, result)
        except Exception:
            logging.getLogger(__name__).exception('刷新数据概况失败')
            with self._lock:
                if self._cache is not None:
                    self._cache = (monotonic() + 30, self._cache[1])
        finally:
            with self._lock:
                self._refreshing = False

    def _statistics(self, now: datetime) -> dict:
        start = now.date() - timedelta(days=365 * 5)
        calendars = {}
        for market in (Market.US, Market.CN):
            try:
                calendars[market.value] = market_sessions(market, start, now)
            except (ValueError, KeyError, RuntimeError):
                logging.getLogger(__name__).exception('完善度交易日历不可用，market=%s', market.value)
                calendars[market.value] = []
        with self.store.connection() as conn:
            total = conn.execute('SELECT COUNT(*) AS n FROM instruments WHERE tradable=1').fetchone()['n']
            rows = conn.execute('''WITH bars AS (
                SELECT market, symbol, COUNT(*) AS bar_count, MIN(session) AS first_session,
                       MAX(session) AS latest_session
                FROM market_bars WHERE session<=? GROUP BY market, symbol
            ) SELECT i.market, COUNT(*) AS total_symbols, COUNT(b.symbol) AS covered_symbols,
                COALESCE(SUM(b.bar_count),0) AS bar_count,
                COUNT(*) FILTER (WHERE b.bar_count>=250) AS history_250_symbols,
                MIN(b.first_session) AS first_session, MAX(b.latest_session) AS latest_session,
                MIN(b.latest_session) AS oldest_latest_session
                FROM instruments i LEFT JOIN bars b ON i.market=b.market AND i.symbol=b.symbol
                WHERE i.tradable=1 AND i.market IN ('US','CN') GROUP BY i.market''',
                (now.date().isoformat(),)).fetchall()
            by_market = {row['market']: dict(row) for row in rows}
            markets = []
            for market, sessions in calendars.items():
                market_row = by_market.get(market, dict(
                    market=market, total_symbols=0, covered_symbols=0, bar_count=0,
                    history_250_symbols=0, first_session=None, latest_session=None,
                    oldest_latest_session=None,
                ))
                for field in ('total_symbols', 'covered_symbols', 'bar_count', 'history_250_symbols'):
                    market_row[field] = int(market_row[field])
                market_row['coverage'] = market_row['covered_symbols'] / market_row['total_symbols'] if market_row['total_symbols'] else 0
                rows = conn.execute('''SELECT i.symbol,d.listing_date,
                    MIN(b.session) AS first_session, MAX(b.session) AS last_session,
                    COUNT(b.session) FILTER(WHERE b.session>=d.listing_date AND b.session=ANY(?::text[])) AS bar_count
                    FROM instruments i LEFT JOIN instrument_listing_dates d ON d.market=i.market AND d.symbol=i.symbol
                    LEFT JOIN market_bars b ON b.market=i.market AND b.symbol=i.symbol
                        AND b.session>=? AND b.session<=?
                    WHERE i.market=? AND i.tradable=1 GROUP BY i.symbol,d.listing_date''',
                    ([day.isoformat() for day in sessions], start.isoformat(),
                     max(sessions, default=start).isoformat(), market)).fetchall()
                completeness = summarize_completeness([dict(row) for row in rows], sessions)
                completeness['listing_date_source'] = 'baostock:ipoDate' if market == 'CN' else 'yahoo:firstTradeDate'
                market_row['completeness'] = completeness
                target = str(sessions[-1]) if sessions else None
                status = conn.execute("""SELECT * FROM daily_checks WHERE market=?
                    ORDER BY session DESC,phase DESC LIMIT 1""", (market,)).fetchone()
                maintenance = None
                if status:
                    detail = loads(status['detail'])
                    maintenance = {**dict(status), 'error': detail.get('error', ''),
                                   'failures': len(detail.get('failures', {})), 'checked': detail.get('checked', 0)}
                    maintenance.pop('detail')
                halted = set()
                if target and market == 'US':
                    check = conn.execute("SELECT result FROM listing_checks WHERE market='US' AND session=?",
                                         (target,)).fetchone()
                    if check:
                        halted.update(loads(check[0])['halted'])
                expected = {r['symbol'] for r in rows if target and r['symbol'] not in halted
                            and (not r['listing_date'] or r['listing_date'] <= target)}
                arrived = sum(r['symbol'] in expected and r['last_session'] == target for r in rows)
                market_row.update(target_session=target, expected=len(expected), arrived=arrived,
                                  missing=len(expected) - arrived, exempt=len(rows) - len(expected) if target else 0,
                                  pool=_pool_summary(conn) if market == 'US' else None, maintenance=maintenance)
                markets.append(market_row)
        return {'dataset_count': int(total), 'markets': markets,
                'raw_fields': ['开盘价', '最高价', '最低价', '收盘价', '成交量', '成交额', '复权口径及数据源']}
