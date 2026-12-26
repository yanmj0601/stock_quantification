"""一次性迁移的事务、备份及历史报告保护契约。"""
import base64
import importlib.util
import json
import os
from pathlib import Path
import stat
import zlib
from unittest.mock import patch

import pytest

from evoquant.storage import PostgreSQLStore

spec = importlib.util.spec_from_file_location('migration', Path(__file__).parents[1] / 'tools/migrate_backtest_metadata.py')
migration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migration)


@pytest.fixture
def conn():
    store = PostgreSQLStore()
    store.initialize()
    with store.connection() as wrapper:
        yield wrapper.raw_conn


def second_connection(conn):
    # psycopg2 会从 conn.dsn 隐去口令。使用已隔离测试库的连接参数，仅继承临时 schema。
    import psycopg2
    return psycopg2.connect(os.environ['EVOQUANT_TEST_DB_URL'],
                            options=conn.get_dsn_parameters()['options'])


def seed(conn, *, status='ready', compressed=False):
    metadata = {'bars': [{'close': 12}], 'benchmark_bars': [], 'universe': ['A'], 'parameters': {'n': 3}, 'engine_version': 'old', 'strategy_code_version': 'old-strategy'}
    if compressed:
        metadata = {'input_encoding': 'zlib-base64-v1', 'input_payload': base64.b64encode(zlib.compress(json.dumps(metadata).encode())).decode(), 'market': 'US'}
    with conn.cursor() as cur:
        cur.execute('''INSERT INTO backtest_runs(id,status,created_at,updated_at,owner,input_hash,snapshot,check_result,report,summary)
            VALUES ('b',%s,'old','old','owner','hash',%s,'{"passed":true}','{"result":42}','{"name":"历史"}')''', (status, json.dumps(metadata)))
        cur.execute('''INSERT INTO task_runs(id,kind,resource_id,status,input_payload,owner,created_at,updated_at,heartbeat_at,deadline_at)
            VALUES ('t','backtest','b','failed',%s,'owner','old','old','old','old')''', (json.dumps(metadata),))
    conn.commit()


def rows(conn):
    with conn.cursor() as cur:
        cur.execute('SELECT status,snapshot,report,check_result,input_hash,summary,updated_at,error FROM backtest_runs')
        business = cur.fetchone()
        cur.execute('SELECT input_payload FROM task_runs')
        task = cur.fetchone()[0]
    conn.rollback()
    return business, task


@pytest.mark.parametrize('compressed', [False, True])
@pytest.mark.parametrize('status', ['ready', 'completed', 'blocked'])
def test_migration_preserves_reports_and_conditions(conn, tmp_path, compressed, status):
    seed(conn, status=status, compressed=compressed)
    before = rows(conn)
    # 盘点不得进入 Python 元数据解码，更不能传输完整行情快照。
    with patch.object(migration, 'clean_metadata', side_effect=AssertionError('盘点不能解码')):
        assert migration.migrate(conn)['backtest_runs'] == 1
    assert rows(conn) == before
    path = tmp_path / 'backup.json'
    result = migration.migrate(conn, apply=True, backup_path=path)
    assert result['task_runs'] == 1
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    backup = json.loads(path.read_text())
    assert backup['backtest_runs'][0]['snapshot'] == before[0][1]
    after, task = rows(conn)
    assert after[0] == ('interrupted' if status == 'ready' else status)
    assert after[2:6] == before[0][2:6]
    assert after[6] != 'old'
    if status == 'ready':
        assert '复制条件新建' in after[7]
    for payload in (json.loads(after[1]), json.loads(task)):
        assert not migration.REMOVED.intersection(payload)
        assert payload['parameters'] == {'n': 3}
        assert payload['engine_version'] == 'old'
        assert payload['strategy_code_version'] == 'old-strategy'
        assert payload['data_mode'] == 'archived-metadata-v1'
    assert migration.migrate(conn, apply=True, backup_path=path)['backtest_runs'] == 0


@pytest.mark.parametrize('table', ['backtest_runs', 'task_runs'])
@pytest.mark.parametrize('status', migration.ACTIVE)
def test_active_refused(conn, tmp_path, table, status):
    seed(conn)
    with conn.cursor() as cur:
        cur.execute(f'UPDATE {table} SET status=%s', (status,))
    conn.commit()
    before = rows(conn)
    with pytest.raises(RuntimeError, match='活跃'):
        migration.migrate(conn, apply=True, backup_path=tmp_path / 'backup.json')
    assert rows(conn) == before
    assert not (tmp_path / 'backup.json').exists()


def test_backup_not_overwritten(conn, tmp_path):
    seed(conn)
    before = rows(conn)
    path = tmp_path / 'backup.json'
    path.write_text('existing')
    with pytest.raises(FileExistsError):
        migration.migrate(conn, apply=True, backup_path=path)
    assert path.read_text() == 'existing'
    assert rows(conn) == before


def test_update_failure_rolls_back_and_retains_backup(conn, tmp_path):
    seed(conn)
    before = rows(conn)
    with conn.cursor() as cur:
        cur.execute("ALTER TABLE task_runs ADD CONSTRAINT reject_migration CHECK(updated_at='old')")
    conn.commit()
    path = tmp_path / 'backup.json'
    with pytest.raises(Exception):
        migration.migrate(conn, apply=True, backup_path=path)
    assert rows(conn) == before
    assert json.loads(path.read_text())['backtest_runs'][0]['id'] == 'b'


def test_requires_absolute_backup(conn):
    with pytest.raises(ValueError):
        migration.migrate(conn, apply=True, backup_path='relative.json')


def test_backup_allows_other_task_heartbeat_but_locks_backtest(conn, tmp_path, monkeypatch):
    import psycopg2

    seed(conn)
    with conn.cursor() as cur:
        cur.execute("""INSERT INTO task_runs(id,kind,status,input_payload,owner,created_at,updated_at,heartbeat_at,deadline_at)
            VALUES ('sync','bar_sync','running','{}','owner','old','old','old','old')""")
    conn.commit()
    original_backup = migration._backup

    def check_locks(path, data):
        # 第二连接沿用 fixture 的 search_path；超时确保错误表锁不会挂住测试。
        with second_connection(conn) as other:
            with other.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout='500ms'")
                cur.execute("UPDATE task_runs SET heartbeat_at='new' WHERE id='sync'")
            other.commit()
            with pytest.raises(psycopg2.errors.LockNotAvailable):
                with other.cursor() as cur:
                    cur.execute("SELECT id FROM task_runs WHERE id='t' FOR UPDATE NOWAIT")
            other.rollback()
        original_backup(path, data)

    monkeypatch.setattr(migration, '_backup', check_locks)
    migration.migrate(conn, apply=True, backup_path=tmp_path / 'backup.json')
    with conn.cursor() as cur:
        cur.execute("SELECT heartbeat_at FROM task_runs WHERE id='sync'")
        assert cur.fetchone()[0] == 'new'
    conn.rollback()


def test_locked_backtest_task_rejects_migration_and_rolls_back(conn, tmp_path):
    import psycopg2

    seed(conn)
    before = rows(conn)
    with second_connection(conn) as other:
        with other.cursor() as cur:
            cur.execute("SELECT id FROM task_runs WHERE id='t' FOR UPDATE")
        path = tmp_path / 'backup.json'
        with pytest.raises(psycopg2.errors.LockNotAvailable):
            migration.migrate(conn, apply=True, backup_path=path)
        assert not path.exists()
        assert rows(conn) == before
        # 迁移回滚释放业务表锁，其他连接仍可正常修改回测记录。
        with other.cursor() as cur:
            cur.execute("SET LOCAL lock_timeout='500ms'")
            cur.execute("UPDATE backtest_runs SET owner='owner' WHERE id='b'")
        other.rollback()
