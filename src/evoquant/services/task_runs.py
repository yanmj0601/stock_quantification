"""管理行情同步任务的生命周期。"""
from __future__ import annotations

import logging
import threading
from contextlib import contextmanager
from datetime import timedelta
from typing import Any, Callable, Iterator, Mapping
from uuid import uuid4

from evoquant.domain import new_id, utc_now
from evoquant.storage import PostgreSQLStore, dumps, loads

PROCESS_ID = uuid4().hex
ACTIVE = ('queued', 'running', 'cancelling')
TERMINAL = ('succeeded', 'partial', 'blocked', 'failed', 'cancelled', 'timed_out', 'interrupted')
HEARTBEAT_TTL = timedelta(minutes=2)
BAR_SYNC_TIMEOUT = timedelta(days=1)


class TaskStopped(RuntimeError):
    """任务已停止，调用方不得继续发布业务结果。"""


class TaskRunService:
    def __init__(self, store: PostgreSQLStore) -> None:
        self.store = store

    def create(self, kind: str, payload: Mapping[str, Any], *, resource_id: str | None = None,
               retry_of: str | None = None, conn: Any = None) -> dict[str, Any]:
        if kind != 'bar_sync':
            raise ValueError('不支持的任务类型')
        now = utc_now()
        key = new_id('task')

        def insert(connection: Any) -> None:
            connection.execute('''INSERT INTO task_runs
                (id,kind,resource_id,status,input_payload,owner,created_at,updated_at,heartbeat_at,deadline_at,retry_of)
                VALUES (?,?,?,'queued',?,?,?,?,?,?,?)''',
                (key, kind, resource_id, dumps(payload), PROCESS_ID, now.isoformat(),
                 now.isoformat(), now.isoformat(), (now + BAR_SYNC_TIMEOUT).isoformat(), retry_of))

        if conn is not None:
            insert(conn)
            return {'id': key}
        with self.store.connection() as connection:
            insert(connection)
        return self.get(key)

    def _recover(self, conn: Any) -> None:
        clock = utc_now()
        now = clock.isoformat()
        conn.execute("""UPDATE task_runs SET status=CASE WHEN deadline_at<=? THEN 'timed_out' ELSE 'interrupted' END,
            error_code=CASE WHEN deadline_at<=? THEN 'deadline_exceeded' ELSE 'worker_lost' END,
            finished_at=?,updated_at=? WHERE kind='bar_sync' AND status IN ('queued','running','cancelling')
            AND (deadline_at<=? OR heartbeat_at<?)""",
            (now, now, now, now, now, (clock - HEARTBEAT_TTL).isoformat()))
        conn.execute("""UPDATE bar_sync_jobs b
            SET status=t.status,updated_at=t.updated_at,finished_at=t.finished_at
            FROM task_runs t WHERE t.kind='bar_sync' AND t.resource_id=b.id
            AND t.status IN ('cancelled','timed_out','interrupted') AND b.status<>t.status""")

    @staticmethod
    def _public(row: Any) -> dict[str, Any]:
        result = dict(row)
        if 'input_payload' in result:
            result['input'] = loads(result.pop('input_payload'))
        result.pop('owner', None)
        result.pop('attempt_token', None)
        total = result['progress_total']
        result['progress'] = min(1.0, result['progress_completed'] / total) if total else None
        return result

    def get(self, key: str) -> dict[str, Any]:
        with self.store.connection() as conn:
            self._recover(conn)
            row = conn.execute(
                "SELECT * FROM task_runs WHERE kind='bar_sync' AND id=?", (key,)
            ).fetchone()
        if row is None:
            raise KeyError(key)
        return self._public(row)

    def summary(self, task: dict[str, Any] | None) -> dict[str, Any] | None:
        return {key:value for key,value in task.items() if key != 'input'} if task else None

    def for_resource(self, resource_id: str) -> dict[str, Any] | None:
        with self.store.connection() as conn:
            row = conn.execute("""SELECT id FROM task_runs WHERE kind='bar_sync' AND resource_id=?
                ORDER BY created_at DESC,id DESC LIMIT 1""", (resource_id,)).fetchone()
        return self.get(row['id']) if row else None

    def list(self, kind: str = 'bar_sync', limit: int = 50) -> list[dict[str, Any]]:
        if kind != 'bar_sync':
            raise ValueError('不支持的任务类型')
        with self.store.connection() as conn:
            self._recover(conn)
            # 列表不加载输入快照，避免逐条触发心跳恢复。
            rows = conn.execute("""SELECT id,kind,resource_id,status,phase,progress_completed,
                progress_total,progress_unit,heartbeat_at,deadline_at,cancel_requested_at,
                retry_of,error_code,error_message,created_at,updated_at,started_at,finished_at
                FROM task_runs WHERE kind=?
                ORDER BY created_at DESC,id DESC LIMIT ?""", (kind, limit)).fetchall()
        return [self._public(row) for row in rows]

    def claim(self, key: str) -> str | None:
        token = uuid4().hex
        with self.store.connection() as conn:
            self._recover(conn)
            now = utc_now().isoformat()
            changed = conn.execute("""UPDATE task_runs
                SET status='running',attempt_token=?,started_at=?,updated_at=?,heartbeat_at=?
                WHERE kind='bar_sync' AND id=? AND status='queued' AND owner=?""",
                (token, now, now, now, key, PROCESS_ID)).rowcount
        return token if changed else None

    def cancel(self, key: str) -> dict[str, Any]:
        self.get(key)
        now = utc_now().isoformat()
        with self.store.connection() as conn:
            conn.execute("""UPDATE task_runs SET cancel_requested_at=?,updated_at=?,
                status=CASE WHEN status='queued' THEN 'cancelled' ELSE 'cancelling' END,
                finished_at=CASE WHEN status='queued' THEN ? ELSE NULL END
                WHERE kind='bar_sync' AND id=? AND status IN ('queued','running')""", (now, now, now, key))
        return self.get(key)

    def checkpoint(self, key: str, token: str, *, phase: str | None = None,
                   completed: int | None = None, total: int | None = None, unit: str | None = None) -> None:
        with self.store.connection() as conn:
            self._recover(conn)
            now = utc_now().isoformat()
            conn.execute("""UPDATE task_runs SET status='cancelled',finished_at=?,updated_at=?,
                phase=COALESCE(?,phase),progress_completed=COALESCE(?,progress_completed),
                progress_total=COALESCE(?,progress_total),progress_unit=COALESCE(?,progress_unit)
                WHERE kind='bar_sync' AND id=? AND attempt_token=? AND status='cancelling'""",
                (now, now, phase, completed, total, unit, key, token))
            changed = conn.execute("""UPDATE task_runs SET heartbeat_at=?,updated_at=?,
                phase=COALESCE(?,phase),progress_completed=COALESCE(?,progress_completed),
                progress_total=COALESCE(?,progress_total),progress_unit=COALESCE(?,progress_unit)
                WHERE kind='bar_sync' AND id=? AND attempt_token=? AND owner=? AND status='running'""",
                (now, now, phase, completed, total, unit, key, token, PROCESS_ID)).rowcount
            if not changed:
                self._recover(conn)
        if not changed:
            raise TaskStopped('任务已取消、中断或超时')

    def require_active_attempt(self, conn: Any, key: str, token: str, *, allow_cancelling: bool = False) -> None:
        """在同一事务锁住任务，禁止失联或超时的执行者提交业务结果。"""
        row = conn.execute("""SELECT status,attempt_token,owner,deadline_at,heartbeat_at
            FROM task_runs WHERE kind='bar_sync' AND id=? FOR UPDATE""", (key,)).fetchone()
        clock = utc_now()
        statuses = ('running', 'cancelling') if allow_cancelling else ('running',)
        if (not row or row['status'] not in statuses or row['attempt_token'] != token
            or row['owner'] != PROCESS_ID or row['deadline_at'] <= clock.isoformat()
            or row['heartbeat_at'] < (clock-HEARTBEAT_TTL).isoformat()):
            raise TaskStopped('任务已取消、中断或超时')

    def finish(self, key: str, token: str, status: str, *, error: str | None = None,
               publish: Callable[[Any], Any] | None = None, resource_id: str | None = None) -> bool:
        if status not in TERMINAL:
            raise ValueError('非法终态')
        self.checkpoint_if_running(key, token)
        with self.store.connection() as conn:
            row = conn.execute("""SELECT status,attempt_token,owner,deadline_at
                FROM task_runs WHERE kind='bar_sync' AND id=? FOR UPDATE""", (key,)).fetchone()
            if not row or row['status'] != 'running' or row['attempt_token'] != token or row['owner'] != PROCESS_ID or row['deadline_at'] <= utc_now().isoformat():
                return False
            if publish:
                publish(conn)
            now = utc_now().isoformat()
            conn.execute('''UPDATE task_runs SET status=?,error_message=?,resource_id=COALESCE(?,resource_id),
                finished_at=?,updated_at=? WHERE kind='bar_sync' AND id=?''',
                (status, error, resource_id, now, now, key))
        return True

    def checkpoint_if_running(self, key: str, token: str) -> bool:
        try:
            self.checkpoint(key, token)
        except TaskStopped:
            return False
        return True

    @contextmanager
    def keepalive(self, key: str, token: str) -> Iterator[None]:
        """独立心跳区分耗时计算和执行进程消失，不代替业务检查点。"""
        stop = threading.Event()
        def pulse():
            while not stop.wait(15):
                try:
                    clock = utc_now()
                    with self.store.connection() as conn:
                        changed = conn.execute("""UPDATE task_runs SET heartbeat_at=?
                            WHERE kind='bar_sync' AND id=? AND attempt_token=? AND owner=?
                            AND status IN ('running','cancelling') AND deadline_at>? AND heartbeat_at>=?""",
                            (clock.isoformat(), key, token, PROCESS_ID, clock.isoformat(),
                             (clock - HEARTBEAT_TTL).isoformat())).rowcount
                    if not changed:
                        return
                except Exception:
                    logging.getLogger(__name__).exception('任务心跳失败 id=%s',key)
        thread = threading.Thread(target=pulse,name='task-heartbeat',daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join(timeout=5)
