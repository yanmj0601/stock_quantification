from evoquant.storage import PostgreSQLStore


def test_default_database_is_nas(monkeypatch):
    monkeypatch.delenv("EVOQUANT_DB_URL", raising=False)
    monkeypatch.setattr(PostgreSQLStore, "initialize", lambda self: None)
    assert PostgreSQLStore().dsn == "postgresql://stock_quantification_app@192.168.124.18:45869/evoquant"


def test_initialization_has_no_historical_migrations():
    import re
    from pathlib import Path
    from unittest.mock import MagicMock

    store = MagicMock()
    PostgreSQLStore.initialize(store)
    conn = store.connection.return_value.__enter__.return_value
    runtime = ' '.join(call.args[0] for call in conn.executescript.call_args_list)
    documented = (Path(__file__).resolve().parents[1] / 'docs/sql/初始化.sql').read_text()
    for script in (runtime, documented):
        assert 'CREATE TABLE IF NOT EXISTS task_runs' in script
        assert not re.search(r'(?i)\b(ALTER|INSERT|UPDATE|DELETE|DROP|TRUNCATE)\b', script)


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
    assert len(runtime) == 26
    assert {"strategies", "strategy_versions", "signal_scans", "signal_results",
            "backtest_runs", "timing_watch_items"}.isdisjoint(runtime)
    assert "universe_snapshots" in runtime
    assert "market_bar_adjustments" in runtime
    assert tables((root / "docs/sql/初始化.sql").read_text()) == runtime
