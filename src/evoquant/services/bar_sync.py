from __future__ import annotations

import logging
from evoquant.services.task_runs import ACTIVE, TaskRunService, TaskStopped

from contextlib import nullcontext
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from collections.abc import Callable

from evoquant.services.security_lifecycle import eligible
from evoquant.domain import Market, new_id, utc_now
from evoquant.providers.base import MarketDataProvider
from evoquant.services.instruments import InstrumentMaster
from evoquant.services.kline_completeness import session_close
from evoquant.services.market_data import MarketDataService, closed_daily_end
from evoquant.services.listing_dates import ListingDateService
from evoquant.storage import PostgreSQLStore, dumps, loads


@dataclass(frozen=True)
class BarSyncJob:
    id: str
    market: Market
    mode: str
    status: str
    batch_size: int
    total_symbols: int
    target_symbols: tuple[str, ...]
    completed_symbols: int
    success_symbols: int
    failed_symbols: int
    progress: float
    failures: tuple[str, ...]
    scheduled_for: str
    started_at: str
    finished_at: str
    created_at: str
    updated_at: str


MAX_SCHEDULED_ATTEMPTS = 3
SCHEDULED_RETRY_DELAY = timedelta(minutes=15)


def _failure_summary(job: BarSyncJob) -> str | None:
    if not job.failed_symbols:
        return None
    # 任务摘要会显示在网页，只输出预设原因，避免原始异常中的代理凭据或第三方响应外泄。
    causes = (
        (("代理",), "行情代理连接失败"),
        (("Yahoo当前地区",), "Yahoo当前地区不可用"),
        (("Yahoo访问被拒绝",), "Yahoo访问被拒绝"),
        (("Yahoo网络",), "Yahoo网络请求失败"),
        (("301607", "长桥月度标的额度"), "长桥月度标的额度已满"),
        (("Tiingo月度标的额度",), "Tiingo月度标的额度已满"),
        (("301606", "HTTP 429", "频率受限"), "行情源限流"),
        (("鉴权", "权限不足"), "行情源鉴权或权限不足"),
        (("历史覆盖", "历史回取", "历史行情混用"), "历史行情回取或覆盖校验失败"),
        (("超时",), "行情请求超时"),
        (("日线数据无效",), "日线数据无效"),
    )
    details = "\n".join(item.partition(":")[2] for item in job.failures)
    labels = [label for markers, label in causes if any(marker in details for marker in markers)]
    reason = "、".join(labels) or "未取得有效日线"
    session = f"{job.scheduled_for} " if job.scheduled_for else ""
    return f"{job.market.value} {session}共 {job.total_symbols} 只，{job.failed_symbols} 只同步失败。{reason}。"


class BarSyncJobService:
    def __init__(self, store: PostgreSQLStore):
        self.store = store

    def create_job(
        self,
        market: Market,
        *,
        mode: str,
        batch_size: int = 25,
        scheduled_for: str = "",
        target_symbols: list[str] | None = None,
    ) -> BarSyncJob:
        if mode not in {"initial", "incremental", "manual", "retry"}:
            raise ValueError(f"unsupported bar sync mode: {mode}")
        symbols = self._symbols(market, target_symbols=target_symbols)
        if not symbols:
            raise ValueError(f"no instruments loaded for {market.value}")
        return self._create_frozen_job(market, symbols, mode=mode, batch_size=batch_size,
                                       scheduled_for=scheduled_for)

    def _create_frozen_job(self, market: Market, symbols: list[str], *, mode: str,
                           batch_size: int, scheduled_for: str = '', conn: Any = None,
                           retry_of: str | None = None) -> BarSyncJob:
        """冻结已确定的目标顺序，后续股票池变化不改变执行或重试范围。"""
        now = utc_now().isoformat()
        job = BarSyncJob(
            id=new_id("barjob"),
            market=market,
            mode=mode,
            status="queued",
            batch_size=max(1, int(batch_size)),
            total_symbols=len(symbols),
            target_symbols=tuple(symbols),
            completed_symbols=0,
            success_symbols=0,
            failed_symbols=0,
            progress=0.0,
            failures=(),
            scheduled_for=scheduled_for,
            started_at="",
            finished_at="",
            created_at=now,
            updated_at=now,
        )
        with (self.store.connection() if conn is None else nullcontext(conn)) as conn:
            conn.execute(
                """
                INSERT INTO bar_sync_jobs (
                    id, market, mode, status, batch_size, total_symbols, target_symbols,
                    completed_symbols, success_symbols, failed_symbols, progress,
                    failures, scheduled_for, started_at, finished_at, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job.id,
                    job.market.value,
                    job.mode,
                    job.status,
                    job.batch_size,
                    job.total_symbols,
                    dumps(list(job.target_symbols)),
                    job.completed_symbols,
                    job.success_symbols,
                    job.failed_symbols,
                    job.progress,
                    dumps(list(job.failures)),
                    job.scheduled_for,
                    None,
                    None,
                    job.created_at,
                    job.updated_at,
                ),
            )
            TaskRunService(self.store).create('bar_sync', {'market':market.value,'mode':mode,
                'batch_size':job.batch_size,'target_symbols':symbols}, resource_id=job.id, retry_of=retry_of, conn=conn)
        return job

    def create_scheduled_attempt(
        self, market: Market, session: date, symbols: list[str], *, now: datetime
    ) -> BarSyncJob | None:
        """串行化同市场同交易日的建单，重试仅拉尚未补齐的冻结标的。"""
        key = session.isoformat()
        with self.store.connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(?))", (f'evoquant.daily-sync:{market.value}:{key}',))
            TaskRunService(self.store)._recover(conn)
            symbols = eligible(conn, market, symbols, session)
            attempts = conn.execute(
                """SELECT target_symbols,status,updated_at FROM bar_sync_jobs
                   WHERE market=? AND mode='incremental' AND scheduled_for=?
                   ORDER BY created_at,id""", (market.value, key),
            ).fetchall()
            if attempts:
                last = attempts[-1]
                if (len(attempts) >= MAX_SCHEDULED_ATTEMPTS
                    or last['status'] in ('queued', 'running', 'cancelling', 'cancelled')
                    or now < datetime.fromisoformat(last['updated_at']) + SCHEDULED_RETRY_DELAY):
                    return None
                # 使用首批冻结范围；已被移出可交易范围的股票无需追补。
                active = set(symbols)
                missing = [symbol for symbol in loads(attempts[0]['target_symbols']) if symbol in active]
                present = self._present_on_session(conn, market, session, missing)
                symbols = [symbol for symbol in missing if symbol not in present]
            else:
                present = self._present_on_session(conn, market, session, symbols)
                symbols = [symbol for symbol in symbols if symbol not in present]
            if not symbols:
                return None
            return self._create_frozen_job(market, symbols, mode='incremental',
                                           batch_size=25, scheduled_for=key, conn=conn)

    def latest_completed_attempt_id(self, market: Market, session: date) -> str | None:
        with self.store.connection() as conn:
            row = conn.execute(
                """SELECT id,status FROM bar_sync_jobs WHERE market=? AND mode='incremental' AND scheduled_for=?
                   ORDER BY created_at DESC,id DESC LIMIT 1""", (market.value, session.isoformat()),
            ).fetchone()
        return row['id'] if row and row['status'] in ('success', 'partial') else None

    @staticmethod
    def _present_on_session(conn, market: Market, session: date, symbols: list[str]) -> set[str]:
        if not symbols:
            return set()
        close = session_close(market, session)
        if close is None:
            return set()
        return {row['symbol'] for row in conn.execute(
            """SELECT symbol FROM market_bars WHERE market=? AND session=? AND symbol=ANY(?)
               AND updated_at::timestamptz>=?""",
            (market.value, session.isoformat(), symbols, close),
        ).fetchall()}

    def create_retry_job(self, source_job_id: str, *, batch_size: int = 1) -> BarSyncJob:
        job, _ = self.retry_or_reuse(source_job_id, batch_size=batch_size)
        return job

    def retry_or_reuse(self, source_job_id: str, *, batch_size: int = 1,
                       task_id: str | None = None) -> tuple[BarSyncJob, bool]:
        """按原任务串行化两处重试入口。新批次、任务及来源关系一起提交。"""
        with self.store.connection() as conn:
            TaskRunService(self.store)._recover(conn)
            task = conn.execute("""
                SELECT id, status, input_payload FROM task_runs
                WHERE kind='bar_sync' AND resource_id=? AND (?::text IS NULL OR id=?)
                ORDER BY created_at DESC, id DESC LIMIT 1 FOR UPDATE
            """, (source_job_id, task_id, task_id)).fetchone()
            if task_id and not task:
                raise KeyError(task_id)
            row = conn.execute("SELECT * FROM bar_sync_jobs WHERE id=? FOR UPDATE",
                               (source_job_id,)).fetchone()
            if row is None:
                raise KeyError(source_job_id)
            source = self._from_row(row)
            if (task['status'] if task else source.status) in ACTIVE:
                raise ValueError('任务尚未结束，不能重试')
            targets = list(source.target_symbols)
            if task:
                active = conn.execute("""
                    SELECT b.* FROM bar_sync_jobs b JOIN task_runs t ON t.resource_id=b.id
                    WHERE t.retry_of=? AND t.kind='bar_sync'
                      AND t.status IN ('queued','running','cancelling') LIMIT 1
                """, (task['id'],)).fetchone()
                if active:
                    return self._from_row(active), False
                targets = loads(task['input_payload']).get('target_symbols', targets)
            remaining = _failed_symbols(source.failures) + targets[source.completed_symbols:]
            symbols = eligible(conn, source.market, list(dict.fromkeys(remaining)))
            if not symbols:
                raise ValueError("source job has no failed symbols to retry")
            job = self._create_frozen_job(
                source.market, symbols, conn=conn, retry_of=task['id'] if task else None,
                mode="initial" if source.mode in {"initial", "manual", "retry"} else "incremental",
                batch_size=batch_size,
            )
            return job, True

    def run_job(self, job_id: str, provider: MarketDataProvider | Callable[[], MarketDataProvider],
                *, today: date | None = None) -> BarSyncJob:
        tasks = TaskRunService(self.store)
        task = tasks.for_resource(job_id)
        if task is None:
            job = self.get_job(job_id)
            task = tasks.create('bar_sync', {'market':job.market.value,'mode':job.mode,
                'batch_size':job.batch_size,'target_symbols':list(job.target_symbols)}, resource_id=job_id)
        token = tasks.claim(task['id'])
        if token is None:
            return self.get_job(job_id)
        def checkpoint(completed, total):
            tasks.checkpoint(task['id'], token, phase='downloading', completed=completed,total=total,unit='symbols')
        def before_write(conn):
            tasks.require_active_attempt(conn, task['id'], token, allow_cancelling=True)

        try:
            with tasks.keepalive(task['id'],token):
                provider = provider() if callable(provider) else provider
                result = self._run_job(job_id, provider, today=today, checkpoint=checkpoint, before_write=before_write)
            status = 'succeeded'
            if result.failed_symbols:
                status = 'partial' if result.success_symbols else 'failed'

            def publish(conn):
                now = utc_now().isoformat()
                conn.execute(
                    'UPDATE bar_sync_jobs SET status=?,finished_at=?,updated_at=? WHERE id=?',
                    ('success' if status == 'succeeded' else status, now, now, job_id),
                )

            tasks.finish(task['id'], token, status, error=_failure_summary(result), publish=publish)
        except TaskStopped:
            pass
        except Exception:
            logging.getLogger(__name__).exception('行情任务失败 id=%s',job_id)
            tasks.finish(task['id'],token,'failed',error='行情执行失败，请查看服务日志',
                publish=lambda conn:conn.execute("UPDATE bar_sync_jobs SET status='failed',finished_at=?,updated_at=? WHERE id=?",(utc_now().isoformat(),utc_now().isoformat(),job_id)))
        tasks.get(task['id'])
        return self.get_job(job_id)

    def _run_job(
        self,
        job_id: str,
        provider: MarketDataProvider,
        *,
        today: date | None = None,
        checkpoint,
        before_write,
    ) -> BarSyncJob:
        job = self.get_job(job_id)
        today = date.fromisoformat(job.scheduled_for) if job.scheduled_for else closed_daily_end(job.market, today)
        symbols = list(job.target_symbols) if job.target_symbols else self._symbols(job.market)
        with self.store.connection() as conn:
            symbols = eligible(conn, job.market, symbols, today)
        checkpoint(0, len(symbols))
        if len(symbols) != job.total_symbols:
            with self.store.connection() as conn:
                before_write(conn)
                conn.execute('UPDATE bar_sync_jobs SET total_symbols=?,target_symbols=? WHERE id=?',
                             (len(symbols), dumps(symbols), job.id))
        self._mark_running(job.id, before_write=before_write)
        InstrumentMaster(self.store).refresh_chinese_names(job.market, symbols)
        completed = 0
        success = 0
        failures: list[str] = []
        market_data = MarketDataService(self.store)
        from evoquant.providers.failover import FailoverProvider
        if job.scheduled_for and isinstance(provider, FailoverProvider):
            provider.required_session = today
        if job.market in (Market.US, Market.CN) and hasattr(provider, 'refetch_selected'):
            from evoquant.services.benchmarks import BenchmarkDataService, US_INDICES
            from evoquant.services.timing_benchmarks import ETF_BENCHMARKS
            from evoquant.services.research_panel import BENCHMARKS
            benchmarks = ((*ETF_BENCHMARKS, *US_INDICES) if job.market is Market.US
                          else (BENCHMARKS[job.market],))
            for symbol in benchmarks:
                try:
                    if not BenchmarkDataService(self.store).sync(
                        provider, market=job.market, symbol=symbol, today=today, before_write=before_write,
                        required_session=today if job.scheduled_for else None,
                    ):
                        logging.getLogger(__name__).warning('基准未更新 symbol=%s session=%s', symbol, today)
                except TaskStopped:
                    raise
                except Exception:
                    logging.getLogger(__name__).warning('基准刷新失败 symbol=%s session=%s', symbol, today)
        for batch in _chunks(symbols, job.batch_size):
            checkpoint(completed, len(symbols))
            batch_success, batch_failures = self._sync_batch(
                market_data,
                provider,
                batch,
                job.market,
                job.mode,
                today,
                before_write,
            )
            if job.scheduled_for:
                with self.store.connection() as conn:
                    present = self._present_on_session(conn, job.market, today, batch)
                details = {entry.split(':', 1)[0]: entry for entry in batch_failures}
                batch_success = len(present)
                batch_failures = [details.get(symbol, f'{symbol}: {today} 缺少目标交易日日线')
                                  for symbol in batch if symbol not in present]
            success += batch_success
            failures.extend(batch_failures)
            completed += len(batch)
            # 已提交的批次先记账，再响应取消，重试只覆盖失败及未处理目标。
            self._update_progress(job.id, completed, success, failures, total=len(symbols), before_write=before_write)
            checkpoint(completed, len(symbols))
            ListingDateService(self.store).refresh(job.market, batch, provider)
        checkpoint(completed, len(symbols))
        return self.get_job(job.id)

    def list_jobs(self) -> list[BarSyncJob]:
        with self.store.connection() as conn:
            TaskRunService(self.store)._recover(conn)
            rows = conn.execute(
                """
                SELECT id, market, mode, status, batch_size, total_symbols,
                       target_symbols,
                       completed_symbols, success_symbols, failed_symbols, progress,
                       failures, scheduled_for, started_at, finished_at, created_at, updated_at
                FROM bar_sync_jobs
                ORDER BY created_at DESC, id DESC
                """
            ).fetchall()
        return [self._from_row(row) for row in rows]

    def list_job_summaries(self, limit: int = 50) -> list[dict]:
        with self.store.connection() as conn:
            TaskRunService(self.store)._recover(conn)
            rows = conn.execute("""
                SELECT id, market, mode, status, batch_size, total_symbols,
                       completed_symbols, success_symbols, failed_symbols, progress,
                       scheduled_for, started_at, finished_at, created_at, updated_at
                FROM bar_sync_jobs ORDER BY created_at DESC, id DESC LIMIT ?
            """, (limit,)).fetchall()
        return [dict(row) for row in rows]

    def get_job(self, job_id: str) -> BarSyncJob:
        with self.store.connection() as conn:
            TaskRunService(self.store)._recover(conn)
            row = conn.execute(
                """
                SELECT id, market, mode, status, batch_size, total_symbols,
                       target_symbols,
                       completed_symbols, success_symbols, failed_symbols, progress,
                       failures, scheduled_for, started_at, finished_at, created_at, updated_at
                FROM bar_sync_jobs
                WHERE id = ?
                """,
                (job_id,),
            ).fetchone()
        if row is None:
            raise KeyError(job_id)
        return self._from_row(row)

    def _symbols(self, market: Market, target_symbols: list[str] | None = None) -> list[str]:
        instruments = [
            instrument.symbol
            for instrument in InstrumentMaster(self.store).list_by_market(market)
            if instrument.tradable
        ]
        if target_symbols is None:
            return instruments
        tradable = set(instruments)
        return [symbol for symbol in dict.fromkeys(target_symbols) if symbol in tradable]

    def _mark_running(self, job_id: str, *, before_write) -> None:
        now = utc_now().isoformat()
        with self.store.connection() as conn:
            before_write(conn)
            conn.execute(
                """
                UPDATE bar_sync_jobs
                SET status = 'running', started_at = COALESCE(started_at, ?), updated_at = ?
                WHERE id = ?
                """,
                (now, now, job_id),
            )

    def _sync_batch(
        self,
        market_data: MarketDataService,
        provider: MarketDataProvider,
        batch: list[str],
        market: Market,
        mode: str,
        today: date,
        before_write,
    ) -> tuple[int, list[str]]:
        try:
            sync = _run_market_sync(market_data, provider, batch, market, mode, today, before_write)
        except TaskStopped:
            raise
        except Exception:
            if len(batch) == 1:
                raise
            return self._sync_symbols_one_by_one(
                market_data,
                provider,
                batch,
                market,
                mode,
                today,
                before_write,
            )
        return sync.success_symbols, list(sync.failures)

    def _sync_symbols_one_by_one(
        self,
        market_data: MarketDataService,
        provider: MarketDataProvider,
        symbols: list[str],
        market: Market,
        mode: str,
        today: date,
        before_write,
    ) -> tuple[int, list[str]]:
        success = 0
        failures: list[str] = []
        for symbol in symbols:
            try:
                sync = _run_market_sync(market_data, provider, [symbol], market, mode, today, before_write)
                success += sync.success_symbols
                failures.extend(sync.failures)
            except TaskStopped:
                raise
            except Exception as exc:
                failures.append(f"{symbol}: {exc}")
        return success, failures

    def _update_progress(
        self,
        job_id: str,
        completed: int,
        success: int,
        failures: list[str],
        *,
        total: int,
        before_write,
    ) -> None:
        progress = round(completed / total, 4) if total else 0.0
        with self.store.connection() as conn:
            before_write(conn)
            conn.execute(
                """UPDATE bar_sync_jobs SET completed_symbols=?, success_symbols=?,
                   failed_symbols=?, progress=?, failures=?, updated_at=? WHERE id=?""",
                (completed, success, len(failures), progress, dumps(failures), utc_now().isoformat(), job_id),
            )

    def _from_row(self, row) -> BarSyncJob:
        return BarSyncJob(
            id=row["id"],
            market=Market(row["market"]),
            mode=row["mode"],
            status=row["status"],
            batch_size=int(row["batch_size"]),
            total_symbols=int(row["total_symbols"]),
            target_symbols=tuple(loads(row["target_symbols"])),
            completed_symbols=int(row["completed_symbols"]),
            success_symbols=int(row["success_symbols"]),
            failed_symbols=int(row["failed_symbols"]),
            progress=float(row["progress"]),
            failures=tuple(loads(row["failures"])),
            scheduled_for=row["scheduled_for"],
            started_at=row["started_at"] or "",
            finished_at=row["finished_at"] or "",
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )


def _chunks(items: list[str], size: int):
    for index in range(0, len(items), size):
        yield items[index : index + size]


def _run_market_sync(
    market_data: MarketDataService,
    provider: MarketDataProvider,
    symbols: list[str],
    market: Market,
    mode: str,
    today: date,
    before_write,
):
    if mode == "incremental":
        return market_data.incremental_sync(provider, symbols, market, end=today, before_write=before_write)
    return market_data.sync_bars(
        provider,
        symbols,
        market,
        today - timedelta(days=365 * 5),
        today,
        before_write=before_write,
    )


def _failed_symbols(failures: tuple[str, ...]) -> list[str]:
    symbols: list[str] = []
    for failure in failures:
        symbol = failure.split(":", 1)[0].strip()
        if symbol:
            symbols.append(symbol)
    return list(dict.fromkeys(symbols))
