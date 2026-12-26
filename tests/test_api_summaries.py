import os
from fastapi.testclient import TestClient
import pytest
from evoquant.api import create_app
from evoquant.domain import Market
from evoquant.services.bar_sync import BarSyncJobService
from evoquant.services.instruments import InstrumentMaster, InstrumentRecord
from evoquant.storage import PostgreSQLStore


@pytest.fixture
def summary_client():
    store = PostgreSQLStore()
    with store.connection() as conn:
        conn.executemany('INSERT INTO signal_results VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', [
            ('scan_test', 'A', 'US', 'A', '甲', 10, 2.0, .1, 'test', '[]', '2026-01-01', 1),
            ('scan_test', 'B', 'CN', 'B', '乙', 10, 3.0, 0, 'test', '[]', '2026-01-01', 1),
            ('scan_test', 'C', 'US', 'C', '丙', 10, 1.0, 0, 'test', '["stale_data"]', '2026-01-01', 2),
        ])
    InstrumentMaster(store).upsert_many([InstrumentRecord('A', Market.US, 'A', '甲', 'NASDAQ', 'USD', '', '', True, 1)])
    BarSyncJobService(store).create_job(Market.US, mode="initial")
    client = TestClient(create_app(store=store))
    login = client.post('/api/auth/login', json={'username': 'admin', 'password': os.environ['EVOQUANT_ADMIN_PASSWORD']})
    client.headers['Authorization'] = 'Bearer ' + login.json()['token']
    return client




def test_bar_job_summaries_omit_large_arrays_and_keep_legacy(summary_client):
    full = summary_client.get('/api/data-sync/bar-jobs').json()
    summary = summary_client.get('/api/data-sync/bar-jobs?summary=true&limit=1')
    assert summary.status_code == 200
    assert len(summary.json()) == 1
    assert 'target_symbols' in full[0]
    assert 'target_symbols' not in summary.json()[0]
    assert 'failures' not in summary.json()[0]
    assert summary.json()[0]['total_symbols'] == full[0]['total_symbols']


def test_sync_summaries_keep_preview_without_large_failure_arrays(summary_client):
    store = summary_client.app.state.store
    with store.connection() as conn:
        conn.execute('INSERT INTO market_sync_jobs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                     ('sync_large', 'US', 'test', 'partial', '', '', 7, 0, 7, 0,
                      '["A", "B", "C", "D", "E", "F", "G"]'))
    payload = summary_client.get('/api/data-sync/jobs?summary=true&limit=1')
    assert payload.status_code == 200
    assert 'failures' not in payload.json()[0]
    assert payload.json()[0]['message'] == '0/7 symbols synced; failures: A, B, C, D, E...'
    assert len(summary_client.get('/api/data-sync/jobs').json()[0]['failures']) == 7
    assert summary_client.get('/api/data-sync/jobs?limit=201').status_code == 422
