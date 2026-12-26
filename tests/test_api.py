from datetime import date

import pytest
from fastapi.testclient import TestClient as BaseTestClient
import os


class TestClient(BaseTestClient):
    __test__ = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        response = self.post("/api/auth/login", json={"username": "admin", "password": os.environ["EVOQUANT_ADMIN_PASSWORD"]})
        assert response.status_code == 200
        self.headers["Authorization"] = "Bearer " + response.json()["token"]


from evoquant.api import create_app
from evoquant.routes.dependencies import _default_provider_factory
from evoquant.domain import Market
from evoquant.providers.base import ProviderBar, ProviderInstrument
from evoquant.storage import PostgreSQLStore




def test_single_job_progress_is_lightweight_and_stale_job_does_not_block(tmp_path):
    from evoquant.services.bar_sync import BarSyncJobService
    from evoquant.services.instruments import InstrumentMaster, InstrumentRecord
    store = PostgreSQLStore()
    client = TestClient(create_app(store=store))
    InstrumentMaster(store).upsert_many([InstrumentRecord('AAA', Market.US, 'AAA', '', '', 'USD', '', '', True, 1)])
    job = BarSyncJobService(store).create_job(Market.US, mode='incremental')
    response = client.get(f'/api/data-sync/bar-jobs/{job.id}')
    assert response.status_code == 200 and response.json()['status'] == 'queued'
    assert 'target_symbols' not in response.json() and 'failures' not in response.json()
    assert 'input' not in response.json()['task']
    with store.connection() as conn:
        conn.execute('UPDATE task_runs SET heartbeat_at=? WHERE resource_id=?', ('2020-01-01T00:00:00+00:00', job.id))
    assert client.get(f'/api/data-sync/bar-jobs/{job.id}').json()['status'] == 'interrupted'
    assert client.get('/api/data-sync/bar-jobs/missing').status_code == 404


class ApiFakeProvider:
    name = "fake"

    def sync_instruments(self, index_id: str) -> list[ProviderInstrument]:
        assert index_id in {"SP500", "ALL", "SP1500", "CSI1800"}
        return [
            ProviderInstrument(
                symbol="AAPL",
                market=Market.US,
                name="Apple",
                name_zh="苹果",
                exchange="NASDAQ",
                currency="USD",
                sector="Technology",
                index_membership="SP500",
                tradable=True,
                lot_size=1,
            )
        ]

    def sync_bars(self, symbols, market, start, end, timeframe="1d"):
        assert symbols == ["AAPL"]
        assert market is Market.US
        assert timeframe == "1d"
        assert start <= date(2026, 1, 2) <= end
        return [
            ProviderBar(
                symbol="AAPL",
                market=Market.US,
                session=date(2026, 1, 2),
                open=99,
                high=101,
                low=98,
                close=100,
                volume=1000,
                amount=100000,
                adjusted=True,
                suspended=False,
                limit_up=False,
                limit_down=False,
                source="fake",
            )
        ]


class LowCoverageApiFakeProvider:
    name = "fake"

    def sync_instruments(self, index_id: str) -> list[ProviderInstrument]:
        assert index_id in {"SP500", "ALL", "SP1500", "CSI1800"}
        return [
            ProviderInstrument(
                symbol=symbol,
                market=Market.US,
                name=symbol,
                name_zh=symbol,
                exchange="NASDAQ",
                currency="USD",
                sector="Technology",
                index_membership="SP500",
                tradable=True,
                lot_size=1,
            )
            for symbol in ("AAPL", "MSFT")
        ]

    def sync_bars(self, symbols, market, start, end, timeframe="1d"):
        assert set(symbols).issubset({"AAPL", "MSFT"})
        if "AAPL" not in symbols:
            return []
        return [
            ProviderBar(
                symbol="AAPL",
                market=Market.US,
                session=date(2026, 1, 1),
                open=99,
                high=101,
                low=98,
                close=100,
                volume=1000,
                amount=100000,
                adjusted=True,
                suspended=False,
                limit_up=False,
                limit_down=False,
                source="fake",
            ),
            ProviderBar(
                symbol="AAPL",
                market=Market.US,
                session=date(2026, 1, 2),
                open=100,
                high=102,
                low=99,
                close=101,
                volume=1000,
                amount=101000,
                adjusted=True,
                suspended=False,
                limit_up=False,
                limit_down=False,
                source="fake",
            ),
        ]


def _client(tmp_path, *, raise_server_exceptions=True, provider_factory=None):
    return TestClient(
        create_app(PostgreSQLStore(), provider_factory=provider_factory),
        raise_server_exceptions=raise_server_exceptions,
    )




def test_healthz(tmp_path):
    client = _client(tmp_path)

    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_default_us_provider_uses_yahoo_tiingo(monkeypatch):
    monkeypatch.setenv("TIINGO_API_KEY", "secret")
    monkeypatch.delenv("EVOQUANT_US_PROVIDER", raising=False)

    provider = _default_provider_factory(Market.US)

    assert provider.primary.name == "yfinance" and provider.backup.name == "tiingo"


def test_legacy_tiingo_environment_does_not_override_new_routing(monkeypatch):
    monkeypatch.setenv("EVOQUANT_US_PROVIDER", "tiingo")
    monkeypatch.delenv("TIINGO_API_KEY", raising=False)

    assert _default_provider_factory(Market.US).backup.name == 'tiingo'
    assert _default_provider_factory(Market.CN).primary.name == 'baostock'


def test_browser_origins_receive_cors_headers(tmp_path):
    client = _client(tmp_path)

    for origin in (
        "http://127.0.0.1:5173",
        "http://localhost:5173",
        "http://127.0.0.1:4173",
        "http://localhost:4173",
        "http://127.0.0.1:57818",
        "http://localhost:57818",
    ):
        response = client.get("/api/studies", headers={"Origin": origin})

        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == origin

        preflight = client.options(
            "/api/studies",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )

        assert preflight.status_code == 200
        assert preflight.headers["access-control-allow-origin"] == origin
        assert "POST" in preflight.headers["access-control-allow-methods"]








def test_empty_collection_endpoints_return_empty_contracts(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOQUANT_LAB_ROOT", str(tmp_path))
    client = _client(tmp_path)

    assert client.get("/api/studies").json()["studies"] == []


def test_data_health_returns_json_summary(tmp_path):
    client = _client(tmp_path)

    response = client.get("/api/data-health")

    assert response.status_code == 200
    assert response.json()['dataset_count'] == 0
    assert len(response.json()['markets']) == 2
    assert all(row['coverage'] == 0 for row in response.json()['markets'])





def test_schedule_api_returns_default_market_schedules(tmp_path):
    client = _client(tmp_path)

    response = client.get("/api/schedules")

    assert response.status_code == 200
    markets = {row["market"] for row in response.json()}
    assert {"US", "CN"}.issubset(markets)


def test_data_sync_api_uses_provider_and_persists_market_data(tmp_path):
    store = PostgreSQLStore()
    client = TestClient(
        create_app(store, provider_factory=lambda market: ApiFakeProvider())
    )

    response = client.post("/api/data-sync/US")

    assert response.status_code == 201
    job = response.json()
    assert job["market"] == "US"
    assert job["provider"] == "fake"
    assert job["coverage"] == 1.0

    jobs = client.get("/api/data-sync/jobs").json()
    assert jobs[0]["id"] == job["id"]
    with store.connection() as conn:
        instrument = conn.execute(
            "SELECT symbol, name_zh FROM instruments WHERE market = 'US'"
        ).fetchone()
        bar = conn.execute(
            "SELECT symbol, close, source FROM market_bars WHERE market = 'US'"
        ).fetchone()
    assert dict(instrument) == {"symbol": "AAPL", "name_zh": "苹果"}
    assert dict(bar) == {"symbol": "AAPL", "close": 100.0, "source": "fake"}


def test_instruments_api_lists_stock_pool_with_cache_status(tmp_path):
    client = _client(tmp_path, provider_factory=lambda market: ApiFakeProvider())
    sync = client.post("/api/data-sync/US")
    assert sync.status_code == 201

    response = client.get("/api/instruments/page?market=US")

    assert response.status_code == 200
    assert response.json()["items"] == [
        {
            "symbol": "AAPL",
            "market": "US",
            "name": "Apple",
            "name_zh": "苹果",
            "exchange": "NASDAQ",
            "currency": "USD",
            "sector": "Technology",
            "index_membership": "SP500",
            "tradable": True,
            "is_manual": False,
            "is_favorite": False,
            "lot_size": 1,
            "bar_count": 1,
            "first_session": "2026-01-02",
            "latest_session": "2026-01-02",
        }
    ]


def test_instrument_sync_api_populates_pool_without_downloading_bars(tmp_path):
    client = _client(tmp_path, provider_factory=lambda market: ApiFakeProvider())

    response = client.post("/api/data-sync/US/instruments")

    assert response.status_code == 201
    assert response.json() == {
        "market": "US",
        "provider": "fake",
        "instrument_count": 1,
    }
    instruments = client.get("/api/instruments/page?market=US").json()["items"]
    assert instruments[0]["symbol"] == "AAPL"
    assert instruments[0]["bar_count"] == 0


def test_bar_sync_job_api_starts_background_job_and_lists_progress(tmp_path):
    client = _client(tmp_path, provider_factory=lambda market: ApiFakeProvider())
    assert client.post("/api/data-sync/US/instruments").status_code == 201

    created = client.post(
        "/api/data-sync/US/bars/jobs",
        json={"mode": "initial", "batch_size": 1},
    )
    jobs = client.get("/api/data-sync/bar-jobs")

    assert created.status_code == 201
    assert created.json()["market"] == "US"
    assert created.json()["mode"] == "initial"
    assert jobs.status_code == 200
    assert jobs.json()[0]["id"] == created.json()["id"]
    assert jobs.json()[0]["total_symbols"] == 1


def test_bar_sync_retry_api_creates_job_for_failed_symbols(tmp_path):
    store = PostgreSQLStore()
    client = TestClient(
        create_app(store, provider_factory=lambda market: LowCoverageApiFakeProvider())
    )
    assert client.post("/api/data-sync/US/instruments").status_code == 201

    created = client.post(
        "/api/data-sync/US/bars/jobs",
        json={"mode": "initial", "batch_size": 2},
    )
    retry = client.post(
        f"/api/data-sync/bar-jobs/{created.json()['id']}/retry",
        json={"batch_size": 1},
    )

    assert retry.status_code == 201
    payload = retry.json()
    assert payload["mode"] == "initial"
    assert payload["target_symbols"] == ["MSFT"]
    assert payload["total_symbols"] == 1


def test_data_sync_api_maps_provider_failures_to_client_error(tmp_path):
    def failing_provider(_market):
        raise RuntimeError("provider dependency missing")

    client = _client(
        tmp_path,
        provider_factory=failing_provider,
        raise_server_exceptions=False,
    )

    response = client.post("/api/data-sync/US")

    assert response.status_code == 400
    assert response.json()["detail"] == "provider dependency missing"


@pytest.mark.parametrize("entry", ["direct", "initial", "incremental", "manual"])
def test_manual_daily_writes_stop_at_last_exchange_close(monkeypatch, entry):
    from datetime import datetime
    from evoquant.services.market_data import MarketDataService
    from test_market_data import _bar

    # 美股周五提前收盘之前，北京已到周六，最近已收盘交易日仍是周三。
    now = datetime.fromisoformat("2026-11-28T01:30:00+08:00")
    monkeypatch.setattr("evoquant.services.market_data.utc_now", lambda: now)
    calls = []

    class DailyProvider(ApiFakeProvider):
        def sync_bars(self, symbols, market, start, end, timeframe="1d"):
            calls.append(end)
            return [_bar("AAPL", end, 100)]

    store = PostgreSQLStore()
    client = TestClient(create_app(store, provider_factory=lambda _: DailyProvider()))
    if entry == "manual":
        response = client.post("/api/instruments/manual", json={"market": "US", "symbol": "AAPL"})
    elif entry == "direct":
        response = client.post("/api/data-sync/US")
    else:
        response = client.post("/api/data-sync/US/bars/jobs", json={"mode": entry, "batch_size": 1})
    assert response.status_code == 201, response.text
    assert calls == [date(2026, 11, 25)]
    assert MarketDataService(store).latest_session(Market.US, ["AAPL"]) == date(2026, 11, 25)
