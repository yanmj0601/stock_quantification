-- PostgreSQL 业务表与 storage.py 同步，认证表由 auth.py 单独初始化。
-- 已有旧表原样保留，初始化不会迁移或删除历史策略与回测数据。
BEGIN;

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

CREATE TABLE IF NOT EXISTS schedule_configs (
    id TEXT PRIMARY KEY,
    market TEXT NOT NULL,
    enabled BIGINT NOT NULL,
    timezone TEXT NOT NULL,
    run_time TEXT NOT NULL,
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

COMMIT;
