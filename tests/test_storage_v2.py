"""独立测试 schema 中验证新库初始化和带有旧表的升级。"""
from pathlib import Path
from unittest.mock import patch

import pytest

from evoquant.storage import PostgreSQLStore

INIT_SQL = (Path(__file__).resolve().parents[1] / 'docs/sql/初始化.sql').read_text()


@pytest.mark.parametrize('source', ['runtime', 'sql'])
def test_v2_tables_are_initialized(source):
    with patch.object(PostgreSQLStore, 'initialize'):
        store = PostgreSQLStore()
    for _ in range(2):
        if source == 'runtime':
            store.initialize()
        else:
            with store.connection() as conn:
                conn.executescript(INIT_SQL)
    with store.connection() as conn:
        rows = conn.execute(
            """
            SELECT table_name AS name
            FROM information_schema.tables
            WHERE table_schema = current_schema()
            """
        ).fetchall()

    table_names = {row["name"] for row in rows}
    assert len(table_names) == 24
    assert {
        "instruments",
        "market_bars",
        "market_sync_jobs",
        "market_quality_reports",
        "bar_sync_jobs",
        "task_runs",
        "schedule_configs",
    }.issubset(table_names)
    assert {"strategies", "strategy_versions", "signal_scans", "signal_results",
            "backtest_runs", "timing_watch_items"}.isdisjoint(table_names)


def test_initialization_ignores_existing_retired_tables():
    # 故意让旧表结构与旧程序不兼容，任何依赖旧列的查询都应使测试失败。
    with patch.object(PostgreSQLStore, 'initialize'):
        store = PostgreSQLStore()
    with store.connection() as conn:
        conn.executescript("""
            CREATE TABLE strategies AS SELECT 1 AS marker;
            CREATE TABLE strategy_versions AS SELECT 2 AS marker;
            CREATE TABLE signal_scans AS SELECT 3 AS marker;
            CREATE TABLE signal_results AS SELECT 4 AS marker;
            CREATE TABLE backtest_runs AS SELECT 5 AS marker;
            CREATE TABLE timing_watch_items AS SELECT 6 AS marker;
        """)
    store.initialize()
    with store.connection() as conn:
        conn.executescript(INIT_SQL)
        rows = conn.execute("""
            SELECT * FROM strategies UNION ALL SELECT * FROM strategy_versions
            UNION ALL SELECT * FROM signal_scans UNION ALL SELECT * FROM signal_results
            UNION ALL SELECT * FROM backtest_runs UNION ALL SELECT * FROM timing_watch_items
            ORDER BY marker
        """).fetchall()
        assert [row['marker'] for row in rows] == [1, 2, 3, 4, 5, 6]
        assert conn.execute('SELECT COUNT(*) AS n FROM task_runs').fetchone()['n'] == 0
