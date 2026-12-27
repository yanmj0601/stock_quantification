from __future__ import annotations

import json
import os
import threading
from queue import Empty, LifoQueue
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any


class PostgresCursorWrapper:
    def __init__(self, raw_cursor):
        self.raw_cursor = raw_cursor

    def execute(self, sql: str, params: Any = None):
        # 项目查询使用 ? 占位符，psycopg2 需要 %s。
        sql = sql.replace("?", "%s")
        self.raw_cursor.execute(sql, params)
        return self

    def executemany(self, sql: str, seq_of_parameters: Any):
        from psycopg2.extras import execute_batch
        sql = sql.replace("?", "%s")
        execute_batch(self.raw_cursor, sql, seq_of_parameters, page_size=500)
        return self

    def insert_values(self, sql: str, rows: list[tuple]) -> None:
        """单次批量写入完整快照或千根日线，值仍由驱动转义。"""
        from psycopg2.extras import execute_values
        execute_values(self.raw_cursor, sql.replace("?", "%s"), rows, page_size=1000)

    def fetchone(self):
        return self.raw_cursor.fetchone()

    def fetchall(self):
        return self.raw_cursor.fetchall()

    @property
    def rowcount(self):
        return self.raw_cursor.rowcount


class PostgresConnectionWrapper:
    def __init__(self, raw_conn):
        self.raw_conn = raw_conn
        self._released = False
        self._cursors = []

    def _check_active(self):
        if self._released:
            raise RuntimeError("database connection handle is closed")

    def release(self):
        self._released = True
        for cursor in self._cursors:
            try:
                cursor.close()
            except Exception:
                pass
        self._cursors.clear()

    def cursor(self):
        self._check_active()
        import psycopg2.extras
        raw_cur = self.raw_conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
        self._cursors.append(raw_cur)
        return PostgresCursorWrapper(raw_cur)

    def execute(self, sql: str, params: Any = None):
        cur = self.cursor()
        cur.execute(sql, params)
        return cur

    def executescript(self, script: str):
        script = script.replace("REAL", "DOUBLE PRECISION")
        script = script.replace("INTEGER", "BIGINT")
        cur = self.cursor()
        cur.raw_cursor.execute(script)
        return cur

    def executemany(self, sql: str, seq_of_parameters: Any):
        cur = self.cursor()
        cur.executemany(sql, seq_of_parameters)
        return cur

    def commit(self):
        self._check_active()
        self.raw_conn.commit()

    def rollback(self):
        self._check_active()
        self.raw_conn.rollback()

    def close(self):
        self._check_active()
        self.release()
        self.raw_conn.close()


class PostgreSQLStore:
    def __init__(self, dsn: str | None = None, *, read_only: bool = False):
        self.dsn = dsn or os.environ.get(
            "EVOQUANT_DB_URL",
            "postgresql://stock_quantification_app@192.168.124.18:45869/evoquant"
        )
        pool_size = int(os.environ.get("EVOQUANT_DB_POOL_SIZE", "16"))
        if not 1 <= pool_size <= 64:
            raise ValueError("EVOQUANT_DB_POOL_SIZE must be between 1 and 64")
        self._idle_connections = LifoQueue(maxsize=pool_size)
        self._pool_slots = threading.BoundedSemaphore(pool_size)
        self._pool_lock = threading.Lock()
        self._closed = False
        self._read_only = read_only
        if not read_only:
            self.initialize()

    def _connect(self):
        import psycopg2
        return psycopg2.connect(self.dsn, connect_timeout=10)

    @contextmanager
    def connection(self) -> Iterator[PostgresConnectionWrapper]:
        if not self._pool_slots.acquire(timeout=30):
            raise TimeoutError("database connection pool is busy")
        conn = None
        wrapped = None
        reusable = True
        try:
            with self._pool_lock:
                if self._closed:
                    raise RuntimeError("database connection pool is closed")
                try:
                    conn = self._idle_connections.get_nowait()
                except Empty:
                    pass
            if conn is not None and conn.closed:
                conn.close()
                conn = None
            if conn is None:
                conn = self._connect()
            try:
                if self._read_only:
                    conn.set_session(readonly=True)
                wrapped = PostgresConnectionWrapper(conn)
                yield wrapped
                conn.commit()
            except BaseException:
                # 回滚失败时丢弃连接，保留原始业务异常。
                try:
                    conn.rollback()
                except Exception:
                    reusable = False
                raise
        finally:
            if wrapped is not None:
                wrapped.release()
            if conn is not None:
                with self._pool_lock:
                    if reusable and not conn.closed and not self._closed:
                        self._idle_connections.put_nowait(conn)
                    else:
                        conn.close()
            self._pool_slots.release()

    def close(self) -> None:
        """关闭空闲连接；在用连接返回时关闭。"""
        with self._pool_lock:
            self._closed = True
            while True:
                try:
                    self._idle_connections.get_nowait().close()
                except Empty:
                    break

    def initialize(self) -> None:
        with self.connection() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS paper_accounts (
                    id TEXT PRIMARY KEY,
                    strategy_key TEXT NOT NULL UNIQUE,
                    definition TEXT NOT NULL,
                    enabled BOOLEAN NOT NULL DEFAULT FALSE,
                    status TEXT NOT NULL DEFAULT 'paused',
                    message TEXT NOT NULL DEFAULT '',
                    activated_at TEXT,
                    trade_from TEXT,
                    last_session TEXT,
                    checked_at TEXT,
                    attempt TEXT,
                    lease_until TEXT,
                    changed_by TEXT NOT NULL,
                    changed_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS paper_days (
                    account_id TEXT NOT NULL REFERENCES paper_accounts(id),
                    session TEXT NOT NULL,
                    equity DOUBLE PRECISION NOT NULL,
                    daily_return DOUBLE PRECISION NOT NULL,
                    benchmark DOUBLE PRECISION NOT NULL,
                    snapshot TEXT NOT NULL,
                    input_hash TEXT NOT NULL,
                    recorded_at TEXT NOT NULL,
                    PRIMARY KEY (account_id, session)
                );

                CREATE TABLE IF NOT EXISTS paper_day_inputs (
                    account_id TEXT NOT NULL,
                    session TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    PRIMARY KEY (account_id, session),
                    FOREIGN KEY (account_id, session) REFERENCES paper_days(account_id, session)
                );

                CREATE TABLE IF NOT EXISTS research_topics (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    note_count BIGINT NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS research_notes (
                    topic_id TEXT NOT NULL REFERENCES research_topics(id),
                    seq BIGINT NOT NULL,
                    kind TEXT NOT NULL,
                    author TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    reply_to BIGINT,
                    PRIMARY KEY (topic_id, seq),
                    FOREIGN KEY (topic_id, reply_to) REFERENCES research_notes(topic_id, seq)
                );

                CREATE TABLE IF NOT EXISTS research_experiments (
                    id TEXT PRIMARY KEY,
                    topic_id TEXT NOT NULL,
                    seq BIGINT NOT NULL,
                    title TEXT NOT NULL,
                    digest TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE (topic_id, seq),
                    FOREIGN KEY (topic_id, seq) REFERENCES research_notes(topic_id, seq)
                );

                CREATE TABLE IF NOT EXISTS paper_alerts (
                    id TEXT PRIMARY KEY,
                    account_id TEXT NOT NULL REFERENCES paper_accounts(id),
                    kind TEXT NOT NULL,
                    message TEXT NOT NULL,
                    occurrences BIGINT NOT NULL,
                    opened_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    resolved_at TEXT,
                    topic_id TEXT REFERENCES research_topics(id)
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_paper_alert_open ON paper_alerts(account_id, kind)
                    WHERE resolved_at IS NULL;

                CREATE TABLE IF NOT EXISTS task_runs (
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL, resource_id TEXT,
                    status TEXT NOT NULL, input_payload TEXT NOT NULL, owner TEXT NOT NULL,
                    attempt_token TEXT, phase TEXT NOT NULL DEFAULT 'queued',
                    progress_completed BIGINT NOT NULL DEFAULT 0, progress_total BIGINT,
                    progress_unit TEXT, heartbeat_at TEXT NOT NULL, deadline_at TEXT NOT NULL,
                    cancel_requested_at TEXT, retry_of TEXT, error_code TEXT, error_message TEXT,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, started_at TEXT, finished_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_task_runs_created ON task_runs(kind,created_at DESC,id DESC);
                CREATE INDEX IF NOT EXISTS idx_task_runs_resource ON task_runs(resource_id);
                CREATE TABLE IF NOT EXISTS instrument_listing_dates (
                    market TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    listing_date TEXT,
                    source TEXT NOT NULL,
                    checked_at TEXT NOT NULL,
                    PRIMARY KEY (market, symbol)
                );
                CREATE TABLE IF NOT EXISTS data_source_settings (
                    provider TEXT PRIMARY KEY,
                    config TEXT NOT NULL,
                    encrypted_api_key TEXT,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS instruments (
                    symbol TEXT NOT NULL,
                    market TEXT NOT NULL,
                    name TEXT NOT NULL,
                    name_zh TEXT NOT NULL,
                    exchange TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    sector TEXT NOT NULL,
                    index_membership TEXT NOT NULL,
                    tradable BIGINT NOT NULL,
                    lot_size BIGINT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (symbol, market)
                );
                CREATE TABLE IF NOT EXISTS security_events (
                    market TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    effective_on TEXT NOT NULL,
                    related TEXT NOT NULL,
                    activated TEXT NOT NULL,
                    evidence TEXT NOT NULL,
                    note TEXT NOT NULL,
                    recorded_at TEXT NOT NULL,
                    PRIMARY KEY (market, symbol)
                );
                CREATE TABLE IF NOT EXISTS listing_checks (
                    market TEXT NOT NULL,
                    session TEXT NOT NULL,
                    checked_at TEXT NOT NULL,
                    identities TEXT NOT NULL,
                    result TEXT NOT NULL,
                    PRIMARY KEY (market, session)
                );
                CREATE TABLE IF NOT EXISTS universe_snapshots (
                    market TEXT NOT NULL CHECK (market IN ('US', 'CN')),
                    kind TEXT NOT NULL CHECK (kind IN ('prior', 'observed', 'historical')),
                    revision TEXT NOT NULL,
                    recorded_at TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    PRIMARY KEY (market, kind, revision)
                );

                CREATE TABLE IF NOT EXISTS instrument_favorites (
                    username TEXT NOT NULL,
                    market TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (username, market, symbol)
                );
                CREATE TABLE IF NOT EXISTS manual_instruments (
                    symbol TEXT NOT NULL,
                    market TEXT NOT NULL,
                    active BIGINT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (symbol, market)
                );
                CREATE TABLE IF NOT EXISTS market_bars (
                    symbol TEXT NOT NULL,
                    market TEXT NOT NULL,
                    session TEXT NOT NULL,
                    open DOUBLE PRECISION NOT NULL,
                    high DOUBLE PRECISION NOT NULL,
                    low DOUBLE PRECISION NOT NULL,
                    close DOUBLE PRECISION NOT NULL,
                    volume DOUBLE PRECISION NOT NULL,
                    amount DOUBLE PRECISION NOT NULL,
                    adjusted BIGINT NOT NULL,
                    suspended BIGINT NOT NULL,
                    limit_up BIGINT NOT NULL,
                    limit_down BIGINT NOT NULL,
                    source TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (symbol, market, session)
                );

CREATE TABLE IF NOT EXISTS market_bar_adjustments (
    symbol TEXT NOT NULL,
    market TEXT NOT NULL,
    session TEXT NOT NULL,
    source TEXT NOT NULL,
    original_open DOUBLE PRECISION NOT NULL,
    original_high DOUBLE PRECISION NOT NULL,
    original_low DOUBLE PRECISION NOT NULL,
    original_close DOUBLE PRECISION NOT NULL,
    adjustment_factor DOUBLE PRECISION NOT NULL,
    cash_dividend DOUBLE PRECISION NOT NULL,
    split_ratio DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (symbol, market, session, source)
);

CREATE TABLE IF NOT EXISTS benchmark_bars (
                    symbol TEXT NOT NULL,
                    market TEXT NOT NULL,
                    session TEXT NOT NULL,
                    open DOUBLE PRECISION NOT NULL,
                    high DOUBLE PRECISION NOT NULL,
                    low DOUBLE PRECISION NOT NULL,
                    close DOUBLE PRECISION NOT NULL,
                    volume DOUBLE PRECISION NOT NULL,
                    amount DOUBLE PRECISION NOT NULL,
                    adjusted BIGINT NOT NULL,
                    suspended BIGINT NOT NULL,
                    limit_up BIGINT NOT NULL,
                    limit_down BIGINT NOT NULL,
                    source TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (symbol, market, session)
                );
                CREATE TABLE IF NOT EXISTS market_sync_jobs (
                    id TEXT PRIMARY KEY,
                    market TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    status TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    total_symbols BIGINT NOT NULL,
                    success_symbols BIGINT NOT NULL,
                    failed_symbols BIGINT NOT NULL,
                    coverage DOUBLE PRECISION NOT NULL,
                    failures TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS market_quality_reports (
                    id TEXT PRIMARY KEY,
                    sync_job_id TEXT NOT NULL,
                    market TEXT NOT NULL,
                    missing_bars BIGINT NOT NULL,
                    duplicate_bars BIGINT NOT NULL,
                    price_anomalies BIGINT NOT NULL,
                    suspended_count BIGINT NOT NULL,
                    limit_up_count BIGINT NOT NULL,
                    limit_down_count BIGINT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS bar_sync_jobs (
                    id TEXT PRIMARY KEY,
                    market TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    status TEXT NOT NULL,
                    batch_size BIGINT NOT NULL,
                    total_symbols BIGINT NOT NULL,
                    completed_symbols BIGINT NOT NULL,
                    success_symbols BIGINT NOT NULL,
                    failed_symbols BIGINT NOT NULL,
                    progress DOUBLE PRECISION NOT NULL,
                    failures TEXT NOT NULL,
                    target_symbols TEXT NOT NULL DEFAULT '[]',
                    scheduled_for TEXT NOT NULL DEFAULT '',
                    started_at TEXT,
                    finished_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS bar_revisions (
                    id TEXT PRIMARY KEY, market TEXT NOT NULL, symbol TEXT NOT NULL, session TEXT NOT NULL,
                    previous TEXT NOT NULL, replacement TEXT NOT NULL, recorded_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS daily_checks (
                    market TEXT NOT NULL, session TEXT NOT NULL, phase TEXT NOT NULL, state TEXT NOT NULL,
                    attempts BIGINT NOT NULL, updated_at TEXT NOT NULL, detail TEXT NOT NULL,
                    PRIMARY KEY (market, session, phase)
                );
                CREATE TABLE IF NOT EXISTS us_pool_snapshots (
                    id TEXT PRIMARY KEY, session TEXT NOT NULL, phase TEXT NOT NULL,
                    known_at TEXT NOT NULL, effective_on TEXT NOT NULL, rule TEXT NOT NULL,
                    digest TEXT NOT NULL, summary TEXT NOT NULL,
                    UNIQUE (session, phase)
                );
                CREATE TABLE IF NOT EXISTS us_pool_entries (
                    snapshot_id TEXT NOT NULL REFERENCES us_pool_snapshots(id), symbol TEXT NOT NULL,
                    security_id TEXT NOT NULL, cik TEXT NOT NULL, name TEXT NOT NULL, listed_on TEXT,
                    price NUMERIC, market_cap NUMERIC, member BOOLEAN NOT NULL, reason TEXT NOT NULL,
                    change TEXT NOT NULL, observation TEXT NOT NULL, PRIMARY KEY (snapshot_id, symbol)
                );
                CREATE TABLE IF NOT EXISTS us_prices (
                    security_id TEXT NOT NULL, session TEXT NOT NULL, symbol TEXT NOT NULL,
                    raw_open DOUBLE PRECISION NOT NULL, raw_high DOUBLE PRECISION NOT NULL,
                    raw_low DOUBLE PRECISION NOT NULL, raw_close DOUBLE PRECISION NOT NULL,
                    open DOUBLE PRECISION NOT NULL, high DOUBLE PRECISION NOT NULL,
                    low DOUBLE PRECISION NOT NULL, close DOUBLE PRECISION NOT NULL,
                    volume DOUBLE PRECISION NOT NULL, amount DOUBLE PRECISION NOT NULL,
                    source TEXT NOT NULL, updated_at TEXT NOT NULL, PRIMARY KEY (security_id, session)
                );
                CREATE TABLE IF NOT EXISTS us_archive_state (
                    security_id TEXT PRIMARY KEY, symbol TEXT NOT NULL, cik TEXT NOT NULL,
                    target TEXT NOT NULL, start_on TEXT NOT NULL, first_session TEXT, latest_session TEXT,
                    bar_count BIGINT NOT NULL, missing BIGINT NOT NULL, state TEXT NOT NULL,
                    attempts BIGINT NOT NULL, reason TEXT NOT NULL, checked_at TEXT NOT NULL,
                    retry_after TEXT, source TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS us_archive_bars (
                    security_id TEXT NOT NULL REFERENCES us_archive_state(security_id),
                    session TEXT NOT NULL, open NUMERIC NOT NULL, high NUMERIC NOT NULL,
                    low NUMERIC NOT NULL, close NUMERIC NOT NULL, volume BIGINT NOT NULL,
                    PRIMARY KEY(security_id, session)
                );
                CREATE TABLE IF NOT EXISTS us_history_state (
                    security_id TEXT PRIMARY KEY, symbol TEXT NOT NULL, session TEXT NOT NULL,
                    phase TEXT NOT NULL, state TEXT NOT NULL, attempts BIGINT NOT NULL,
                    detail TEXT NOT NULL, checked_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS schedule_configs (
                    id TEXT PRIMARY KEY,
                    market TEXT NOT NULL,
                    enabled BIGINT NOT NULL,
                    timezone TEXT NOT NULL,
                    run_time TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )


def dumps(value: Any) -> str:
    return json.dumps(_thaw(value), ensure_ascii=False, sort_keys=True)


def loads(value: str) -> Any:
    return json.loads(value)


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw(nested) for key, nested in value.items()}
    if isinstance(value, tuple):
        return [_thaw(nested) for nested in value]
    if isinstance(value, list):
        return [_thaw(nested) for nested in value]
    return value
