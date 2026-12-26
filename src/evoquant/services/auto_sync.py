from __future__ import annotations

import logging
import os
from collections.abc import Callable
from datetime import datetime
from zoneinfo import ZoneInfo

from evoquant.services.security_lifecycle import Lifecycle
from evoquant.domain import Market
from evoquant.providers.base import MarketDataProvider
from evoquant.services.bar_sync import BarSyncJob, BarSyncJobService
from evoquant.services.instruments import InstrumentMaster
from evoquant.services.kline_completeness import latest_completed_session
from evoquant.services.market_data import MarketDataService
from evoquant.services.scheduler import SchedulerService
from evoquant.storage import PostgreSQLStore


class AutoBarSyncService:
    def __init__(
        self,
        store: PostgreSQLStore,
        provider_factory: Callable[[Market], MarketDataProvider],
    ):
        self.store = store
        self.provider_factory = provider_factory

    def run_due_once(self, *, now: datetime | None = None, market: Market | None = None) -> list[BarSyncJob]:
        now = now or datetime.now(tz=ZoneInfo("UTC"))
        created: list[BarSyncJob] = []
        for config in SchedulerService(self.store).list_configs():
            if not config.enabled or (market is not None and config.market != market):
                continue
            local_now = now.astimezone(ZoneInfo(config.timezone))
            try:
                target = latest_completed_session(config.market, now)
            except ValueError:
                logging.getLogger(__name__).exception('无法确定同步交易日 market=%s', config.market.value)
                continue
            # 服务跨日恢复时仍可以补最近已收盘交易日。
            if target is None or (target == local_now.date() and local_now.strftime("%H:%M") < config.run_time):
                continue
            if config.market is Market.US and os.getenv('EVOQUANT_US_LIFECYCLE') == '1':
                Lifecycle(self.store).check_daily(target)
            symbols = [
                item.symbol
                for item in InstrumentMaster(self.store).list_by_market(config.market)
                if item.tradable
            ]
            if not symbols or MarketDataService(self.store).latest_session(config.market, symbols) is None:
                continue
            service = BarSyncJobService(self.store)
            job = service.create_scheduled_attempt(config.market, target, symbols, now=now)
            if job is not None:
                completed = service.run_job(job.id, lambda: self.provider_factory(config.market), today=target)
                created.append(completed)
        return created
