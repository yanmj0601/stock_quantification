from __future__ import annotations

from dataclasses import dataclass
import os

from evoquant.domain import Market, new_id, utc_now
from evoquant.storage import PostgreSQLStore


def nas_owns_scheduler() -> bool:
    """只有部署主机的私密环境显式声明角色，共享库中的开关不能给本机授权。"""
    return os.getenv('EVOQUANT_SCHEDULER_OWNER') == 'nas'


def pool_maintenance_enabled() -> bool:
    return nas_owns_scheduler() and os.getenv('EVOQUANT_DAILY_POOL') == '1'


@dataclass(frozen=True)
class ScheduleConfig:
    id: str
    market: Market
    enabled: bool
    timezone: str
    run_time: str
    updated_at: str


class SchedulerService:
    def __init__(self, store: PostgreSQLStore):
        self.store = store
        self._ensure_defaults()

    def list_configs(self) -> list[ScheduleConfig]:
        with self.store.connection() as conn:
            rows = conn.execute(
                """
                SELECT id, market, enabled, timezone, run_time, updated_at
                FROM schedule_configs
                ORDER BY market ASC
                """
            ).fetchall()
        return [
            ScheduleConfig(
                id=row["id"],
                market=Market(row["market"]),
                enabled=bool(row["enabled"]),
                timezone=row["timezone"],
                run_time=row["run_time"],
                updated_at=row["updated_at"],
            )
            for row in rows
        ]

    def set_enabled(self, market: Market, enabled: bool) -> ScheduleConfig:
        self._ensure_defaults()
        now = utc_now().isoformat()
        with self.store.connection() as conn:
            conn.execute(
                """
                UPDATE schedule_configs
                SET enabled = ?, updated_at = ?
                WHERE market = ?
                """,
                (1 if enabled else 0, now, market.value),
            )
        return next(config for config in self.list_configs() if config.market is market)

    def _ensure_defaults(self) -> None:
        now = utc_now().isoformat()
        defaults = [
            (new_id("sched"), Market.CN.value, 1, "Asia/Shanghai", "18:30", now),
            (new_id("sched"), Market.US.value, 1, "America/New_York", "16:30", now),
        ]
        with self.store.connection() as conn:
            for row in defaults:
                existing = conn.execute(
                    "SELECT timezone, run_time FROM schedule_configs WHERE market = ?", (row[1],)
                ).fetchone()
                if existing is None:
                    conn.execute(
                        """
                        INSERT INTO schedule_configs (
                            id, market, enabled, timezone, run_time, updated_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        row,
                    )
                elif (row[1] == Market.CN.value and existing["timezone"] == row[3]
                      and existing["run_time"] == "15:30"):
                    # 老默认排程会在数据发布前耗尽重试。条件更新保留启停状态及并发修改。
                    conn.execute(
                        """UPDATE schedule_configs SET run_time=?, updated_at=?
                           WHERE market=? AND timezone=? AND run_time='15:30'""",
                        (row[4], now, row[1], row[3]),
                    )
