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
    def __init__(self, dsn: str | None = None):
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
                CREATE TABLE IF NOT EXISTS backtest_runs (
    id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    owner TEXT NOT NULL,
    current_session TEXT,
    input_hash TEXT NOT NULL,
    snapshot TEXT NOT NULL,
    check_result TEXT NOT NULL,
    report TEXT,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_backtest_runs_created ON backtest_runs(created_at DESC, id DESC);

-- 列表摘要独立保存；旧快照仅在迁移时解析一次，保留原始输入及报告。
ALTER TABLE backtest_runs ADD COLUMN IF NOT EXISTS summary TEXT;
UPDATE backtest_runs AS target SET summary=source.summary
FROM (
    SELECT id, json_build_object('market', meta.market, 'name', meta.configuration->>'name',
                                'strategy_template', meta.strategy_template)::text AS summary
    FROM backtest_runs
    CROSS JOIN LATERAL json_to_record(snapshot::json)
        AS meta(market TEXT, configuration JSON, strategy_template TEXT)
    WHERE summary IS NULL
) AS source
WHERE target.id=source.id;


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
                CREATE TABLE IF NOT EXISTS strategies (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    market TEXT NOT NULL,
                    asset_class TEXT NOT NULL,
                    template_id TEXT NOT NULL,
                    parameters TEXT NOT NULL,
                    status TEXT NOT NULL,
                    version BIGINT NOT NULL,
                    metrics TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS strategy_versions (
                    strategy_id TEXT NOT NULL REFERENCES strategies(id),
                    version BIGINT NOT NULL,
                    name TEXT NOT NULL,
                    market TEXT NOT NULL,
                    template_id TEXT NOT NULL,
                    parameters TEXT NOT NULL,
                    PRIMARY KEY (strategy_id, version)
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
                CREATE TABLE IF NOT EXISTS signal_scans (
                    id TEXT PRIMARY KEY,
                    strategy_template TEXT NOT NULL,
                    parameters TEXT NOT NULL,
                    market_scope TEXT NOT NULL,
                    as_of_date TEXT NOT NULL,
                    coverage TEXT NOT NULL,
                    status TEXT NOT NULL,
                    error_message TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS signal_results (
                    scan_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    market TEXT NOT NULL,
                    name TEXT NOT NULL,
                    name_zh TEXT NOT NULL,
                    close DOUBLE PRECISION NOT NULL,
                    score DOUBLE PRECISION NOT NULL,
                    target_weight DOUBLE PRECISION NOT NULL,
                    reason TEXT NOT NULL,
                    risk_flags TEXT NOT NULL,
                    as_of_date TEXT NOT NULL,
                    rank BIGINT NOT NULL,
                    PRIMARY KEY (scan_id, symbol, market)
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
            _ensure_column(
                conn,
                "bar_sync_jobs",
                "scheduled_for",
                "VARCHAR NOT NULL DEFAULT ''",
            )
            _ensure_column(
                conn,
                "bar_sync_jobs",
                "target_symbols",
                "VARCHAR NOT NULL DEFAULT '[]'",
            )


            conn.executescript("""
-- 历史业务记录幂等补充任务摘要，不搬迁或删除原业务数据。
INSERT INTO task_runs(id,kind,resource_id,status,input_payload,owner,created_at,updated_at,heartbeat_at,deadline_at,finished_at,error_message)
SELECT 'legacy_scan_'||s.id,'signal_scan',s.id,
    CASE WHEN s.status='success' THEN 'succeeded' ELSE s.status END,
    json_build_object('strategy_template',s.strategy_template,'parameters',s.parameters::json,
        'markets',s.market_scope::json)::text,'legacy',s.created_at,s.created_at,s.created_at,'9999-01-01T00:00:00+00:00',s.created_at,s.error_message
FROM signal_scans s WHERE NOT EXISTS(SELECT 1 FROM task_runs t WHERE t.resource_id=s.id)
ON CONFLICT(id) DO NOTHING;
INSERT INTO task_runs(id,kind,resource_id,status,input_payload,owner,created_at,updated_at,heartbeat_at,deadline_at,finished_at,error_message)
SELECT 'legacy_bt_'||b.id,'backtest',b.id,
    CASE WHEN b.status='completed' THEN 'succeeded' WHEN b.status='checking' THEN 'queued' ELSE b.status END,
    b.snapshot,'legacy',b.created_at,b.updated_at,b.updated_at,'9999-01-01T00:00:00+00:00',
    CASE WHEN b.status IN ('queued','running','checking') THEN NULL ELSE b.updated_at END,b.error
FROM backtest_runs b WHERE b.status<>'ready' AND NOT EXISTS(SELECT 1 FROM task_runs t WHERE t.resource_id=b.id)
ON CONFLICT(id) DO NOTHING;
INSERT INTO task_runs(id,kind,resource_id,status,input_payload,owner,created_at,updated_at,heartbeat_at,deadline_at,started_at,finished_at,progress_completed,progress_total,progress_unit)
SELECT 'legacy_bar_'||b.id,'bar_sync',b.id,
    CASE WHEN b.status='success' THEN 'succeeded' ELSE b.status END,
    json_build_object('market',b.market,'mode',b.mode,'batch_size',b.batch_size,'target_symbols',b.target_symbols::json)::text,
    'legacy',b.created_at,b.updated_at,b.updated_at,'9999-01-01T00:00:00+00:00',b.started_at,b.finished_at,b.completed_symbols,b.total_symbols,'symbols'
FROM bar_sync_jobs b WHERE NOT EXISTS(SELECT 1 FROM task_runs t WHERE t.resource_id=b.id)
ON CONFLICT(id) DO NOTHING;
                """)

Store = PostgreSQLStore


def dumps(value: Any) -> str:
    return json.dumps(_thaw(value), ensure_ascii=False, sort_keys=True)


def loads(value: str) -> Any:
    return json.loads(value)


def _ensure_column(
    conn: Any,
    table_name: str,
    column_name: str,
    column_definition: str,
) -> None:
    columns = {
        row["column_name"]
        for row in conn.execute(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = current_schema() AND table_name = ?
            """,
            (table_name,),
        ).fetchall()
    }
    if column_name not in columns:
        conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_definition}")


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw(nested) for key, nested in value.items()}
    if isinstance(value, tuple):
        return [_thaw(nested) for nested in value]
    if isinstance(value, list):
        return [_thaw(nested) for nested in value]
    return value
