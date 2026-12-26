from evoquant.storage import PostgreSQLStore, _ensure_column


def test_default_database_is_nas(monkeypatch):
    monkeypatch.delenv("EVOQUANT_DB_URL", raising=False)
    monkeypatch.setattr(PostgreSQLStore, "initialize", lambda self: None)
    assert PostgreSQLStore().dsn == "postgresql://stock_quantification_app@192.168.124.18:45869/evoquant"


def test_schema_inspection_uses_current_schema_and_only_alters_if_missing():
    from unittest.mock import Mock

    conn = Mock()
    result = conn.execute.return_value
    result.fetchall.return_value = [{"column_name": "scheduled_for"}]
    _ensure_column(conn, "bar_sync_jobs", "scheduled_for", "TEXT")
    assert conn.execute.call_count == 1
    query, params = conn.execute.call_args.args
    assert "table_schema = current_schema()" in query
    assert "table_name = ?" in query
    assert params == ("bar_sync_jobs",)

    conn.reset_mock()
    result.fetchall.return_value = []
    _ensure_column(conn, "bar_sync_jobs", "scheduled_for", "TEXT")
    assert conn.execute.call_count == 2
    conn.execute.assert_called_with("ALTER TABLE bar_sync_jobs ADD COLUMN scheduled_for TEXT")


def test_documented_initialization_sql_matches_runtime_tables():
    """检查 DDL 漂移，包括 PostgreSQL 包装器执行的类型转换。"""
    import ast
    from pathlib import Path
    import re

    root = Path(__file__).resolve().parents[1]

    def tables(script):
        return {
            name: re.sub(r"\s+", " ", body).strip()
            for name, body in re.findall(
                r"CREATE TABLE IF NOT EXISTS (\w+)\s*\((.*?)\)\s*(?:;|$)",
                script,
                flags=re.S,
            )
        }

    runtime = {}
    for relative in ("storage.py",):
        module = ast.parse((root / "src/evoquant" / relative).read_text())
        for node in ast.walk(module):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                script = node.value
                runtime.update(tables(script))
    assert len(runtime) == 21
    assert "timing_watch_items" not in runtime
    assert "universe_snapshots" in runtime
    assert "market_bar_adjustments" in runtime
    assert tables((root / "docs/sql/初始化.sql").read_text()) == runtime
