from dataclasses import replace
from datetime import date

import pytest

from evoquant.domain import Market
from evoquant.providers.base import PriceAdjustment, ProviderBar, ProviderInstrument
from evoquant.providers.failover import FailoverProvider
from evoquant.services.market_data import MarketDataService
from evoquant.storage import PostgreSQLStore


class FakeProvider:
    name = "fake"

    def __init__(
        self,
        bars: list[ProviderBar],
        instruments: list[ProviderInstrument] | None = None,
    ):
        self.bars = bars
        self.instruments = instruments or []
        self.calls = []

    def sync_instruments(self, index_id: str) -> list[ProviderInstrument]:
        return self.instruments

    def sync_bars(self, symbols, market, start, end, timeframe="1d"):
        self.calls.append((tuple(symbols), market, start, end, timeframe))
        return [
            bar
            for bar in self.bars
            if bar.symbol in symbols and bar.market is market and start <= bar.session <= end
        ]


def _bar(symbol: str, session: date, close: float = 10.0) -> ProviderBar:
    return ProviderBar(
        symbol=symbol,
        market=Market.US,
        session=session,
        open=close - 1,
        high=close + 1,
        low=close - 2,
        close=close,
        volume=1000,
        amount=close * 1000,
        adjusted=True,
        suspended=False,
        limit_up=False,
        limit_down=False,
        source="fake",
    )


def test_sync_bars_records_coverage_and_persists_bars(tmp_path):
    service = MarketDataService(PostgreSQLStore())
    provider = FakeProvider([_bar("AAPL", date(2026, 1, 2))])

    job = service.sync_bars(
        provider,
        ["AAPL", "MSFT"],
        Market.US,
        date(2026, 1, 1),
        date(2026, 1, 5),
    )
    bars = service.list_bars(Market.US, ["AAPL"], date(2026, 1, 1), date(2026, 1, 5))

    assert job.total_symbols == 2
    assert job.success_symbols == 1
    assert job.failed_symbols == 1
    assert job.coverage == 0.5
    assert bars[0].symbol == "AAPL"
    assert bars[0].close == 10.0


def test_batch_quality_report_does_not_rescan_other_stocks():
    store = PostgreSQLStore()
    service = MarketDataService(store)
    bad = replace(_bar('OTHER', date(2026, 1, 2)), high=1.0)
    service.sync_bars(FakeProvider([bad]), ['OTHER'], Market.US, date(2026, 1, 1), date(2026, 1, 3))
    job = service.sync_bars(FakeProvider([_bar('AAPL', date(2026, 1, 2))]), ['AAPL'], Market.US, date(2026, 1, 1), date(2026, 1, 3))
    with store.connection() as conn:
        report = conn.execute('SELECT price_anomalies FROM market_quality_reports WHERE sync_job_id=?', (job.id,)).fetchone()
    assert report['price_anomalies'] == 0


def test_incremental_weekend_does_not_request_or_fail_cached_friday():
    service = MarketDataService(PostgreSQLStore())
    service.sync_bars(FakeProvider([_bar('AAPL', date(2026, 1, 9))]), ['AAPL'], Market.US, date(2026, 1, 1), date(2026, 1, 9))
    # 旧版周五的盘中价不能在周末仅因命中缓存而获得收盘后的写入时间。
    original = '2026-01-09T15:30:00+00:00'
    with service.store.connection() as conn:
        conn.execute('UPDATE market_bars SET updated_at=?', (original,))
    provider = FakeProvider([])
    job = service.incremental_sync(provider, ['AAPL'], Market.US, date(2026, 1, 10))
    assert provider.calls == []
    assert job.success_symbols == 1 and job.failed_symbols == 0
    with service.store.connection() as conn:
        assert conn.execute('SELECT updated_at FROM market_bars').fetchone()['updated_at'] == original


def test_list_sync_jobs_exposes_timing_and_operator_message(tmp_path):
    service = MarketDataService(PostgreSQLStore())
    provider = FakeProvider([_bar("AAPL", date(2026, 1, 2))])

    created = service.sync_bars(
        provider,
        ["AAPL", "MSFT"],
        Market.US,
        date(2026, 1, 1),
        date(2026, 1, 5),
    )
    listed = service.list_sync_jobs()[0]

    assert listed.id == created.id
    assert listed.started_at
    assert listed.finished_at
    assert listed.message == "1/2 symbols synced; failures: MSFT"


def test_incremental_sync_starts_after_latest_cached_date(tmp_path):
    service = MarketDataService(PostgreSQLStore())
    initial_provider = FakeProvider([_bar("AAPL", date(2026, 1, 2))])
    update_provider = FakeProvider([_bar("AAPL", date(2026, 1, 5), close=11.0)])

    service.sync_bars(
        initial_provider,
        ["AAPL"],
        Market.US,
        date(2026, 1, 1),
        date(2026, 1, 2),
    )
    service.incremental_sync(update_provider, ["AAPL"], Market.US, end=date(2026, 1, 5))

    assert update_provider.calls[0][2] == date(2026, 1, 3)
    bars = service.list_bars(Market.US, ["AAPL"], date(2026, 1, 1), date(2026, 1, 5))
    assert [bar.close for bar in bars] == [10.0, 11.0]


def test_source_switch_reloads_entire_existing_history():
    service = MarketDataService(PostgreSQLStore())
    old_day, new_day = date(2026, 1, 2), date(2026, 1, 5)
    service.sync_bars(FakeProvider([_bar('AAPL', old_day)]), ['AAPL'], Market.US, old_day, old_day)
    backup = FakeProvider([replace(_bar('AAPL', day), source='backup') for day in [old_day, new_day]])
    job = service.incremental_sync(FailoverProvider(FakeProvider([]), backup), ['AAPL'], Market.US, new_day)
    rows = service.list_bars(Market.US, ['AAPL'], old_day, new_day)
    assert job.success_symbols == 1
    assert {row.source for row in rows} == {'backup'}
    assert backup.calls[-1][2] == old_day


def test_incomplete_backup_history_preserves_existing_data_and_reports_failure():
    service = MarketDataService(PostgreSQLStore())
    old_day, new_day = date(2026, 1, 2), date(2026, 1, 5)
    service.sync_bars(FakeProvider([_bar('AAPL', old_day)]), ['AAPL'], Market.US, old_day, old_day)
    backup = FakeProvider([replace(_bar('AAPL', new_day), source='backup')])
    job = service.incremental_sync(FailoverProvider(FakeProvider([]), backup), ['AAPL'], Market.US, new_day)
    assert job.failed_symbols == 1
    assert [row.source for row in service.list_bars(Market.US, ['AAPL'], old_day, new_day)] == ['fake']


@pytest.mark.parametrize('failure', ['incomplete', 'exception', 'dividend'])
def test_failed_history_refresh_tries_remaining_source_for_that_stock_only(failure):
    old, new = date(2026, 1, 2), date(2026, 1, 5)
    service = MarketDataService(PostgreSQLStore())
    service.sync_bars(FakeProvider([_bar('A', old), _bar('B', old)]), ['A', 'B'], Market.US, old, old)

    class Selected(FakeProvider):
        name = 'longbridge'

        def sync_bars(self, symbols, market, start, end, timeframe='1d'):
            if start == old and failure == 'exception':
                raise RuntimeError('secret-proxy')
            return super().sync_bars(symbols, market, start, end, timeframe)

    latest = replace(_bar('A', new), source='longbridge')
    if failure == 'dividend':
        latest = replace(latest, source='fake', adjustment=PriceAdjustment((9, 11, 8, 10), 1, cash_dividend=1))
    backup = FakeProvider([replace(_bar('A', day, 20), source='tiingo') for day in (old, new)])
    provider = FailoverProvider(FakeProvider([_bar('B', new)]), Selected([latest]), backup)
    provider.required_session = new
    job = service.incremental_sync(provider, ['A', 'B'], Market.US, new)
    assert job.status == 'success' and job.failures == ()
    assert [call[0] for call in backup.calls] == [('A',)]
    assert [row.source for row in service.list_bars(Market.US, ['A'], old, new)] == ['tiingo', 'tiingo']
    assert [row.source for row in service.list_bars(Market.US, ['B'], old, new)] == ['fake', 'fake']


@pytest.mark.parametrize('fault', ['missing_old', 'missing_new', 'mixed'])
def test_history_fallback_never_drops_required_dates_or_mixes_sources(fault):
    old, new = date(2026, 1, 2), date(2026, 1, 5)
    service = MarketDataService(PostgreSQLStore())
    service.sync_bars(FakeProvider([_bar('A', old)]), ['A'], Market.US, old, old)
    selected = FakeProvider([replace(_bar('A', new), source='longbridge')])
    selected.name = 'longbridge'
    fallback = [replace(_bar('A', day), source='tiingo') for day in (old, new)]
    if fault == 'mixed':
        fallback[1] = replace(fallback[1], source='other')
    else:
        fallback.pop(0 if fault == 'missing_old' else 1)
    third = FakeProvider(fallback)
    third.name = 'tiingo'
    provider = FailoverProvider(FakeProvider([]), selected, third)
    provider.required_session = new

    job = service.incremental_sync(provider, ['A'], Market.US, new)
    assert job.status == 'failed' and job.success_symbols == 0
    assert job.failures[0].startswith('A: ')
    assert '长桥' in job.failures[0] and '历史覆盖不完整' in job.failures[0]
    assert 'Tiingo' in job.failures[0]
    assert service.list_sync_jobs()[0].failures == job.failures
    assert [(r.session, r.source) for r in service.list_bars(Market.US, ['A'], old, new)] == [(old, 'fake')]


def test_failure_details_survive_grouped_incremental_requests_and_legacy_codes():
    old, new = date(2026, 1, 2), date(2026, 1, 5)
    service = MarketDataService(PostgreSQLStore())
    service.sync_bars(FakeProvider([_bar('A', old)]), ['A'], Market.US, old, old)

    class Detailed(FakeProvider):
        name = 'longbridge'

        def sync_bars(self, symbols, *args):
            self.failures = {s: '长桥月度标的额度已满（301607）' for s in symbols}
            return []

    job = service.incremental_sync(Detailed([]), ['A', 'B'], Market.US, new)
    assert job.failures == ('A: 长桥月度标的额度已满（301607）', 'B: 长桥月度标的额度已满（301607）')
    legacy = service.incremental_sync(FakeProvider([]), ['A'], Market.US, new)
    assert legacy.failures == ('A',)


def test_scheduled_partial_history_keeps_prior_days_but_reports_target_missing():
    old, new = date(2026, 1, 2), date(2026, 1, 5)
    service = MarketDataService(PostgreSQLStore())
    provider = FailoverProvider(FakeProvider([_bar('A', old)]), FakeProvider([]))
    provider.required_session = new
    job = service.sync_bars(provider, ['A'], Market.US, old, new)
    assert job.status == 'failed' and '缺少目标交易日日线' in job.failures[0]
    assert [r.session for r in service.list_bars(Market.US, ['A'], old, new)] == [old]


def _bao_row(day, close):
    return replace(_bar("600000", day, close), market=Market.CN, source="baostock")


@pytest.mark.parametrize("changed", [True, False])
def test_baostock_increment_compares_overlap_before_refreshing_history(changed):
    first, previous, current = date(2026, 12, 21), date(2026, 12, 22), date(2026, 12, 23)
    service = MarketDataService(PostgreSQLStore())
    source = FakeProvider([_bao_row(first, 100), _bao_row(previous, 102)])
    source.name = "baostock"
    service.sync_bars(source, ["600000"], Market.CN, first, previous)
    factor = 0.5 if changed else 1
    source.bars = [_bao_row(first, 100 * factor), _bao_row(previous, 102 * factor),
                   _bao_row(current, 104 * factor)]
    source.calls.clear()
    job = service.incremental_sync(FailoverProvider(source, FakeProvider([])), ["600000"], Market.CN, current)
    assert job.status == "success"
    rows = service.list_bars(Market.CN, ["600000"], first, current)
    assert [bar.close for bar in rows] == [100 * factor, 102 * factor, 104 * factor]
    assert [call[2] for call in source.calls] == ([previous, first] if changed else [previous])


@pytest.mark.parametrize("missing", ["first", "previous", "current"])
def test_baostock_incomplete_refresh_keeps_old_scale(missing):
    first, previous, current = date(2026, 12, 21), date(2026, 12, 22), date(2026, 12, 23)
    service = MarketDataService(PostgreSQLStore())
    source = FakeProvider([_bao_row(first, 100), _bao_row(previous, 102)])
    source.name = "baostock"
    service.sync_bars(source, ["600000"], Market.CN, first, previous)
    source.bars = [bar for label, bar in (("first", _bao_row(first, 50)),
                                           ("previous", _bao_row(previous, 51)),
                                           ("current", _bao_row(current, 52))) if label != missing]
    job = service.incremental_sync(FailoverProvider(source, FakeProvider([])), ["600000"], Market.CN, current)
    assert job.status == "failed"
    rows = service.list_bars(Market.CN, ["600000"], first, current)
    assert [bar.close for bar in rows] == [100, 102]


def test_sync_bars_rejects_provider_rows_after_the_last_close(monkeypatch):
    from datetime import datetime
    market = Market.US
    prior, today = date(2026, 12, 22), date(2026, 12, 23)
    now = datetime.fromisoformat("2026-12-23T15:00:00+00:00")
    monkeypatch.setattr("evoquant.services.market_data.utc_now", lambda: now)

    class LooseProvider(FakeProvider):
        def sync_bars(self, symbols, market, start, end, timeframe="1d"):
            return self.bars

    service = MarketDataService(PostgreSQLStore())
    provider = LooseProvider([_bar("A", prior), _bar("A", today)])
    service.sync_bars(provider, ["A"], market, prior, today)
    assert service.latest_session(market, ["A"]) == prior


def test_baostock_partial_rebase_without_scheduled_target_preserves_history():
    previous, partial, current = date(2026, 12, 21), date(2026, 12, 22), date(2026, 12, 23)
    service = MarketDataService(PostgreSQLStore())
    source = FakeProvider([_bao_row(previous, 100)])
    source.name = "baostock"
    service.sync_bars(source, ["600000"], Market.CN, previous, previous)
    source.bars = [_bao_row(previous, 50), _bao_row(partial, 51)]
    provider = FailoverProvider(source, FakeProvider([]))
    provider.required_session = current
    job = service.incremental_sync(provider, ["600000"], Market.CN, current)
    assert job.status == "failed"
    rows = service.list_bars(Market.CN, ["600000"], previous, current)
    assert [bar.close for bar in rows] == [100]


def test_baostock_overlap_alone_does_not_prevent_backup_from_updating():
    previous, current = date(2026, 12, 22), date(2026, 12, 23)
    service = MarketDataService(PostgreSQLStore())
    source = FakeProvider([_bao_row(previous, 100)])
    source.name = "baostock"
    service.sync_bars(source, ["600000"], Market.CN, previous, previous)
    backup = FakeProvider([replace(_bao_row(day, 50), source="yfinance:ohlc-v2") for day in [previous, current]])
    job = service.incremental_sync(FailoverProvider(source, backup), ["600000"], Market.CN, current)
    assert job.status == "success"
    rows = service.list_bars(Market.CN, ["600000"], previous, current)
    assert [bar.close for bar in rows] == [50, 50]
