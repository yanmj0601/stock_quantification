"""一次性归档旧回测输入；默认只盘点，写入前必须生成私密备份。"""
from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import zlib

import psycopg2
from psycopg2.extras import RealDictCursor

REMOVED = {'bars', 'benchmark_bars', 'input_payload', 'input_encoding'}
ACTIVE = ('queued', 'running', 'checking', 'cancelling')
REASON = '历史回测输入已归档，请复制条件新建回测。'


def clean_metadata(value: dict) -> dict:
    """仅在迁移工具内解包旧输入，外层元数据优先。"""
    result = {}
    if 'input_payload' in value:
        if value.get('input_encoding') != 'zlib-base64-v1':
            raise ValueError('无法识别历史输入编码，已停止迁移')
        decoded = json.loads(zlib.decompress(base64.b64decode(value['input_payload'], validate=True)))
        if not isinstance(decoded, dict):
            raise ValueError('历史输入必须是对象')
        result.update(clean_metadata(decoded))
    result.update({k: v for k, v in value.items() if k not in REMOVED})
    result.setdefault('data_mode', 'archived-metadata-v1')
    return result


def _backup(path: Path, rows: dict) -> None:
    """独占创建，落盘完成后才允许数据库更新。"""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        os.fchmod(stream.fileno(), 0o600)
        json.dump(rows, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())


def migrate(conn, *, apply: bool = False, backup_path=None) -> dict:
    """使用独立原始连接；盘点只做 SQL 聚合，不验证旧压缩编码。"""
    path = Path(backup_path) if backup_path is not None else None
    if apply and (path is None or not path.is_absolute()):
        raise ValueError('写入必须指定绝对路径备份')
    if conn.autocommit:
        raise ValueError('迁移连接必须关闭自动提交')
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SET LOCAL lock_timeout = '5s'")
            cur.execute("SET LOCAL statement_timeout = '600s'" if apply
                        else "SET LOCAL statement_timeout = '120s'")
            # 与业务准入采用相同锁顺序；只锁回测任务行，避免阻塞其他任务心跳。
            cur.execute("SELECT pg_advisory_xact_lock(hashtext('evoquant.backtest.admission'))")
            cur.execute('LOCK TABLE backtest_runs IN SHARE ROW EXCLUSIVE MODE')
            cur.execute("SELECT id FROM task_runs WHERE kind='backtest' FOR UPDATE NOWAIT")
            cur.execute('SELECT count(*) AS n FROM backtest_runs WHERE status IN %s', (ACTIVE,))
            active = cur.fetchone()['n']
            cur.execute("SELECT count(*) AS n FROM task_runs WHERE kind='backtest' AND status IN %s", (ACTIVE,))
            active += cur.fetchone()['n']
            if active:
                raise RuntimeError('存在活跃回测，已停止迁移')
            changes = {'backtest_runs': [], 'task_runs': []}
            counts = {}
            for table, column in [('backtest_runs', 'snapshot'), ('task_runs', 'input_payload')]:
                # ready 快照可能有数百 MB，CASE 保证无需解析它即可计数。
                legacy = (f"({column}::jsonb ?| ARRAY['bars','benchmark_bars',"
                          f"'input_payload','input_encoding'] OR NOT {column}::jsonb ? 'data_mode')")
                predicate = (f"CASE WHEN status='ready' THEN TRUE ELSE {legacy} END"
                             if table == 'backtest_runs' else f"kind='backtest' AND {legacy}")
                cur.execute(f'SELECT count(*) AS n FROM {table} WHERE {predicate}')
                counts[table] = cur.fetchone()['n']
                if apply:
                    cur.execute(f'SELECT * FROM {table} WHERE {predicate} ORDER BY id')
                    for row in cur.fetchall():
                        cleaned = clean_metadata(json.loads(row[column]))
                        changes[table].append((dict(row), cleaned))
            cur.execute("SELECT count(*) AS n FROM backtest_runs WHERE status='ready'")
            counts['ready_interrupted'] = cur.fetchone()['n']
            if apply and any(changes.values()):
                _backup(path, {table: [row for row, _ in rows] for table, rows in changes.items()})
                now = datetime.now(timezone.utc).isoformat()
                for row, cleaned in changes['backtest_runs']:
                    cur.execute('UPDATE backtest_runs SET snapshot=%s, status=%s, error=%s, updated_at=%s WHERE id=%s',
                                (json.dumps(cleaned, ensure_ascii=False), 'interrupted' if row['status'] == 'ready' else row['status'], REASON if row['status'] == 'ready' else row['error'], now, row['id']))
                for row, cleaned in changes['task_runs']:
                    cur.execute('UPDATE task_runs SET input_payload=%s, updated_at=%s WHERE id=%s',
                                (json.dumps(cleaned, ensure_ascii=False), now, row['id']))
        if apply:
            conn.commit()
        else:
            conn.rollback()
        return {'applied': apply, **counts}
    except BaseException:
        conn.rollback()
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--backup', type=Path)
    args = parser.parse_args()
    try:
        with psycopg2.connect(os.environ['EVOQUANT_DB_URL']) as conn:
            result = migrate(conn, apply=args.apply, backup_path=args.backup)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except Exception:
        # 数据库异常可能包含连接参数或完整数据，CLI只输出固定错误。
        print('迁移未完成，事务已回滚；请检查连接、活跃任务、编码及备份路径。', file=__import__('sys').stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
