from datetime import date
from types import SimpleNamespace

from evoquant.domain import Market
from evoquant.providers.base import ProviderBar
from evoquant.services.bar_sync import BarSyncJobService
from evoquant.services.instruments import InstrumentMaster, InstrumentRecord
from evoquant.services.market_data import MarketDataService
from evoquant.services.task_runs import TaskRunService
from evoquant.storage import PostgreSQLStore


class RecordingProvider:
    name = "fake"

    def __init__(self):
        self.calls = []

    def sync_instruments(self, index_id: str):
        return []

    def sync_bars(self, symbols, market, start, end, timeframe="1d"):
        self.calls.append((tuple(symbols), market, start, end, timeframe))
        bars = []
        for symbol in symbols:
            bars.append(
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
            )
        return bars


def test_incremental_sync_uses_each_symbols_own_latest_date():
    store = PostgreSQLStore()
    data = MarketDataService(store)
    seed = RecordingProvider()
    data.sync_bars(seed, ['AAA'], Market.US, date(2026, 1, 1), date(2026, 1, 8))
    data.sync_bars(seed, ['BBB'], Market.US, date(2026, 1, 1), date(2026, 1, 2))
    data.sync_bars(seed, ['DONE'], Market.US, date(2026, 1, 1), date(2026, 1, 10))
    provider = RecordingProvider()
    result = data.incremental_sync(provider, ['AAA', 'BBB', 'NEW', 'DONE'], Market.US, date(2026, 1, 10))
    starts = {symbol: call[2] for call in provider.calls for symbol in call[0]}
    assert starts == {'AAA': date(2026, 1, 9), 'BBB': date(2026, 1, 3), 'NEW': date(2021, 1, 11)}
    assert result.success_symbols == 4
    assert result.failed_symbols == 0


class PartiallyAvailableProvider(RecordingProvider):
    def __init__(self, available: set[str]):
        super().__init__()
        self.available = available

    def sync_bars(self, symbols, market, start, end, timeframe="1d"):
        self.calls.append((tuple(symbols), market, start, end, timeframe))
        bars = []
        for symbol in symbols:
            if symbol not in self.available:
                continue
            bars.append(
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
            )
        return bars


class FailingBatchProvider(RecordingProvider):
    def sync_bars(self, symbols, market, start, end, timeframe="1d"):
        self.calls.append((tuple(symbols), market, start, end, timeframe))
        if len(symbols) > 1:
            raise RuntimeError("batch transport failed")
        if symbols == ["BBB"]:
            raise RuntimeError("symbol transport failed")
        return [
            ProviderBar(
                symbol=symbols[0],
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


def test_initial_bar_sync_job_runs_in_batches_and_persists_progress(tmp_path):
    store = PostgreSQLStore()
    InstrumentMaster(store).upsert_many([_instrument("AAA"), _instrument("BBB"), _instrument("CCC")])
    provider = RecordingProvider()
    service = BarSyncJobService(store)

    job = service.create_job(Market.US, mode="initial", batch_size=2)
    completed = service.run_job(job.id, provider, today=date(2026, 1, 10))

    assert [call[0] for call in provider.calls] == [("AAA", "BBB"), ("CCC",)]
    assert provider.calls[0][2] == date(2021, 1, 11)
    assert completed.status == "success"
    assert completed.completed_symbols == 3
    assert completed.success_symbols == 3
    assert completed.progress == 1.0
    assert len(MarketDataService(store).list_bars(Market.US, ["AAA", "BBB", "CCC"], date(2026, 1, 1), date(2026, 1, 10))) == 3


def test_incremental_bar_sync_job_starts_after_latest_cached_session(tmp_path):
    store = PostgreSQLStore()
    InstrumentMaster(store).upsert_many([_instrument("AAA")])
    provider = RecordingProvider()
    market_data = MarketDataService(store)
    market_data.sync_bars(provider, ["AAA"], Market.US, date(2026, 1, 1), date(2026, 1, 2))
    provider.calls.clear()

    job = BarSyncJobService(store).create_job(Market.US, mode="incremental", batch_size=10)
    BarSyncJobService(store).run_job(job.id, provider, today=date(2026, 1, 5))

    assert provider.calls[0][2] == date(2026, 1, 3)
    assert provider.calls[0][3] == date(2026, 1, 5)


def test_retry_bar_sync_job_targets_failed_symbols_only(tmp_path):
    store = PostgreSQLStore()
    InstrumentMaster(store).upsert_many([_instrument("AAA"), _instrument("BBB"), _instrument("CCC")])
    service = BarSyncJobService(store)
    original_provider = PartiallyAvailableProvider({"AAA"})

    original = service.create_job(Market.US, mode="initial", batch_size=3)
    completed_original = service.run_job(
        original.id,
        original_provider,
        today=date(2026, 1, 10),
    )

    retry = service.create_retry_job(completed_original.id, batch_size=1)
    retry_provider = PartiallyAvailableProvider({"AAA", "BBB", "CCC"})
    completed_retry = service.run_job(
        retry.id,
        retry_provider,
        today=date(2026, 1, 11),
    )

    assert retry.mode == "initial"
    assert retry.target_symbols == ("BBB", "CCC")
    assert [call[0] for call in retry_provider.calls] == [("BBB",), ("CCC",)]
    assert completed_retry.status == "success"
    assert completed_retry.success_symbols == 2


def test_no_bars_marks_both_job_and_task_failed_and_can_retry():
    store = PostgreSQLStore()
    InstrumentMaster(store).upsert_many([_instrument("AAA"), _instrument("BBB")])
    service = BarSyncJobService(store)
    job = service.create_job(Market.US, mode="incremental", scheduled_for="2026-01-05")
    result = service.run_job(job.id, PartiallyAvailableProvider(set()))
    task = TaskRunService(store).for_resource(job.id)
    assert result.status == task["status"] == "failed"
    assert (result.completed_symbols, result.failed_symbols) == (2, 2)
    assert "2" in task["error_message"] and "2026-01-05" in task["error_message"]
    retry = service.create_retry_job(job.id)
    assert retry.target_symbols == ("AAA", "BBB")
    assert service.run_job(retry.id, RecordingProvider(), today=date(2026, 1, 5)).status == "success"
    assert TaskRunService(store).for_resource(retry.id)["error_message"] is None


def test_task_summary_limits_failure_details_to_known_causes(monkeypatch):
    store = PostgreSQLStore()
    InstrumentMaster(store).upsert_many([_instrument("AAA"), _instrument("BBB")])
    service = BarSyncJobService(store)
    job = service.create_job(Market.US, mode="incremental")
    receipt = SimpleNamespace(
        success_symbols=0,
        failures=(
            "AAA: Yahoo 代理解析失败，长桥月度标的额度已满（301607）",
            "BBB: 长桥历史覆盖不完整，Tiingo月度标的额度已满 (sensitive-response)",
        ),
    )
    monkeypatch.setattr(MarketDataService, "incremental_sync", lambda *a, **kw: receipt)
    service.run_job(job.id, RecordingProvider())
    message = TaskRunService(store).for_resource(job.id)["error_message"]
    assert all(label in message for label in ("代理", "长桥月度标的额度", "Tiingo月度标的额度", "历史"))
    assert "sensitive-response" not in message
    assert service.create_retry_job(job.id).target_symbols == ("AAA", "BBB")


def test_bar_sync_job_falls_back_to_single_symbol_requests_after_batch_error(tmp_path):
    store = PostgreSQLStore()
    InstrumentMaster(store).upsert_many([_instrument("AAA"), _instrument("BBB"), _instrument("CCC")])
    provider = FailingBatchProvider()
    service = BarSyncJobService(store)

    job = service.create_job(Market.US, mode="initial", batch_size=3)
    completed = service.run_job(job.id, provider, today=date(2026, 1, 10))

    assert [call[0] for call in provider.calls] == [
        ("AAA", "BBB", "CCC"),
        ("AAA",),
        ("BBB",),
        ("CCC",),
    ]
    assert completed.status == "partial"
    task = TaskRunService(store).for_resource(job.id)
    assert task["status"] == "partial"
    assert "1" in task["error_message"] and "symbol transport failed" not in task["error_message"]
    assert completed.success_symbols == 2
    assert completed.failed_symbols == 1
    assert completed.failures == ("BBB: symbol transport failed",)
    assert len(MarketDataService(store).list_bars(Market.US, ["AAA", "CCC"], date(2026, 1, 1), date(2026, 1, 10))) == 2
