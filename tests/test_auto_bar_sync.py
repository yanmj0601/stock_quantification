from dataclasses import replace
from datetime import date, datetime
from zoneinfo import ZoneInfo

from evoquant.domain import Market
from evoquant.providers.base import ProviderBar
from evoquant.services.auto_sync import AutoBarSyncService
from evoquant.services.instruments import InstrumentMaster, InstrumentRecord
from evoquant.services.market_data import MarketDataService
from evoquant.services.scheduler import SchedulerService
from evoquant.storage import PostgreSQLStore


class Provider:
    name = "fake"

    def sync_instruments(self, index_id: str):
        return []

    def sync_bars(self, symbols, market, start, end, timeframe="1d"):
        return [
            ProviderBar(
                symbol=symbol,
                market=market,
                session=end,
                open=10,
                high=11,
                low=9,
                close=10,
                volume=1000,
                amount=10000,
                adjusted=True,
                suspended=False,
                limit_up=False,
                limit_down=False,
                source="fake",
            )
            for symbol in symbols
        ]


def _instrument(symbol: str) -> InstrumentRecord:
    return InstrumentRecord(
        symbol=symbol,
        market=Market.US,
        name=symbol,
        name_zh=symbol,
        exchange="NYSE",
        currency="USD",
        sector="",
        index_membership="SP500",
        tradable=True,
        lot_size=1,
    )


def test_auto_sync_creates_incremental_job_after_market_close_once_per_day(tmp_path):
    store = PostgreSQLStore()
    InstrumentMaster(store).upsert_many([_instrument("AAA")])
    MarketDataService(store).sync_bars(Provider(), ["AAA"], Market.US, date(2026, 1, 1), date(2026, 1, 2))
    service = AutoBarSyncService(store, provider_factory=lambda market: Provider())

    created = service.run_due_once(
        now=datetime(2026, 1, 5, 17, 0, tzinfo=ZoneInfo("America/New_York"))
    )
    duplicate = service.run_due_once(
        now=datetime(2026, 1, 5, 17, 30, tzinfo=ZoneInfo("America/New_York"))
    )

    assert len(created) == 1
    assert created[0].mode == "incremental"
    assert created[0].status == "success"
    assert duplicate == []


def test_auto_sync_skips_market_without_initial_bars(tmp_path):
    store = PostgreSQLStore()
    InstrumentMaster(store).upsert_many([_instrument("AAA")])
    service = AutoBarSyncService(store, provider_factory=lambda market: Provider())

    created = service.run_due_once(
        now=datetime(2026, 1, 5, 17, 0, tzinfo=ZoneInfo("America/New_York"))
    )

    assert created == []


def test_auto_sync_recovers_latest_completed_session_on_weekend_or_holiday(tmp_path):
    store = PostgreSQLStore()
    InstrumentMaster(store).upsert_many([_instrument("AAA")])
    MarketDataService(store).sync_bars(Provider(), ["AAA"], Market.US, date(2026, 1, 1), date(2026, 1, 2))
    service = AutoBarSyncService(store, provider_factory=lambda market: Provider())

    zone = ZoneInfo("America/New_York")
    assert service.run_due_once(now=datetime(2026, 1, 3, 18, tzinfo=zone)) == []
    recovered = service.run_due_once(now=datetime(2026, 1, 19, 18, tzinfo=zone))
    assert len(recovered) == 1
    assert recovered[0].scheduled_for == "2026-01-16"
    with store.connection() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM bar_sync_jobs").fetchone()['n'] == 1


def test_cn_schedule_waits_for_evening_data_release():
    store = PostgreSQLStore()
    instrument = replace(_instrument("600519"), market=Market.CN, exchange="SH", currency="CNY")
    InstrumentMaster(store).upsert_many([instrument])
    MarketDataService(store).sync_bars(
        Provider(), [instrument.symbol], Market.CN, date(2026, 1, 5), date(2026, 1, 5)
    )
    service = AutoBarSyncService(store, provider_factory=lambda market: Provider())
    zone = ZoneInfo("Asia/Shanghai")
    assert service.run_due_once(
        now=datetime(2026, 1, 6, 18, 29, tzinfo=zone), market=Market.CN
    ) == []
    jobs = service.run_due_once(now=datetime(2026, 1, 6, 18, 30, tzinfo=zone), market=Market.CN)
    assert [(job.scheduled_for, job.status) for job in jobs] == [("2026-01-06", "success")]


def test_scheduler_upgrades_only_previous_cn_defaults_once():
    store = PostgreSQLStore()
    with store.connection() as conn:
        conn.executemany(
            "INSERT INTO schedule_configs (id, market, enabled, timezone, run_time, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                ("cn", "CN", 0, "Asia/Shanghai", "15:30", "old"),
                ("us", "US", 1, "America/New_York", "15:30", "old"),
            ],
        )
    schedules = SchedulerService(store).list_configs()
    cn, us = schedules
    assert (cn.id, cn.run_time, cn.enabled) == ("cn", "18:30", False)
    assert (us.id, us.run_time, us.updated_at) == ("us", "15:30", "old")
    assert SchedulerService(store).list_configs() == schedules
    with store.connection() as conn:
        conn.execute("UPDATE schedule_configs SET run_time='20:00' WHERE market='CN'")
    assert SchedulerService(store).list_configs()[0].run_time == "20:00"


def test_scheduled_sync_replaces_only_unclosed_cache_even_on_short_day():
    from test_market_data import FakeProvider, _bar
    store = PostgreSQLStore()
    InstrumentMaster(store).upsert_many([_instrument("EARLY"), _instrument("CLOSED")])
    day = date(2026, 11, 27)
    data = MarketDataService(store)
    data.sync_bars(FakeProvider([_bar("EARLY", day, 100), _bar("CLOSED", day, 110)]),
                   ["EARLY", "CLOSED"], Market.US, day, day)
    # 感恩节次日美股提前到 18:00 UTC 收盘，保留已取得的正式收盘价。
    with store.connection() as conn:
        conn.executemany("UPDATE market_bars SET updated_at=? WHERE symbol=?",
                         [("2026-11-27T17:30:00+00:00", "EARLY"), ("2026-11-27T18:01:00+00:00", "CLOSED")])
    provider = FakeProvider([_bar("EARLY", day, 111), _bar("CLOSED", day, 112)])
    sync = AutoBarSyncService(store, lambda _: provider)
    jobs = sync.run_due_once(market=Market.US, now=datetime.fromisoformat("2026-11-27T23:00:00+00:00"))
    assert [(job.target_symbols, job.status) for job in jobs] == [(("EARLY",), "success")]
    assert data.list_bars(Market.US, ["EARLY"], day, day)[0].close == 111
    assert data.list_bars(Market.US, ["CLOSED"], day, day)[0].close == 110


def test_stale_intraday_cache_cannot_turn_failed_download_into_success():
    from test_market_data import FakeProvider, _bar
    store = PostgreSQLStore()
    day = date(2026, 12, 23)
    InstrumentMaster(store).upsert_many([_instrument("EARLY")])
    data = MarketDataService(store)
    data.sync_bars(FakeProvider([_bar("EARLY", day, 100)]), ["EARLY"], Market.US, day, day)
    with store.connection() as conn:
        conn.execute("UPDATE market_bars SET updated_at=?", ("2026-12-23T16:00:00+00:00",))
    sync = AutoBarSyncService(store, lambda _: FakeProvider([]))
    jobs = sync.run_due_once(market=Market.US, now=datetime.fromisoformat("2026-12-23T23:00:00+00:00"))
    assert [job.status for job in jobs] == ["failed"]
