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

-- 2026-10-17：双模块整理不改变DDL；旧策略交易状态仅由应用读取兼容，不修改历史数据。
-- PostgreSQL 初始化契约与 storage.py 同步；认证表由 auth.py 确保创建。
-- 已下线的 paper_* 与 risk_state 不再创建；存量清理需先备份并停用旧后端。
-- Run against an existing empty application database; no credentials or seed records.
BEGIN;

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

-- Additive migrations also applied by PostgreSQLStore.initialize().
ALTER TABLE bar_sync_jobs ADD COLUMN IF NOT EXISTS scheduled_for VARCHAR NOT NULL DEFAULT '';
ALTER TABLE bar_sync_jobs ADD COLUMN IF NOT EXISTS target_symbols VARCHAR NOT NULL DEFAULT '[]';

COMMIT;

-- 历史回测实验与冻结输入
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


-- 2026-10-18：backtest_runs.snapshot 新记录仅保存条件与股票元数据，不保存行情；沿用现有TEXT列，无DDL迁移。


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
