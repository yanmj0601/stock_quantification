"""逐一验证 OpenAPI 全部操作；只使用独立测试库和确定性行情提供方。"""
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
from time import perf_counter
from urllib.parse import urlsplit

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from evoquant.api import create_app
from evoquant.domain import Market
from evoquant.providers.base import ProviderBar, ProviderInstrument
from evoquant.storage import PostgreSQLStore


class InventoryProvider:
    name = 'inventory-test'

    def __init__(self, market):
        self.market = market

    def sync_instruments(self, index_id):
        return [ProviderInstrument(symbol, self.market, symbol, '测试股票', 'TEST',
                                   'USD' if self.market is Market.US else 'CNY', '', 'SP500' if self.market is Market.US else 'CSI800', True,
                                   1 if self.market is Market.US else 100)
                for symbol in ('AAA', 'BBB', 'CCC', 'MISS')]

    def sync_bars(self, symbols, market, start, end, timeframe='1d'):
        return [ProviderBar(symbol, market, session, price, price + 1, price - 1,
                            price, 10000, 1000000, True, False, False, False, self.name)
                for symbol in symbols if symbol != 'MISS'
                for day in range(12)
                for session in [date(2026, 1, 1) + timedelta(days=day)] if start <= session <= end
                for price in [100 + day]]


def test_every_openapi_operation_has_successful_authenticated_workflow(monkeypatch, tmp_path):
    app = create_app(store=PostgreSQLStore(), provider_factory=InventoryProvider)
    client = TestClient(app)
    records = {}

    def request(method, path, body=None, expected=200):
        started = perf_counter()
        response = client.request(method, path, json=body)
        elapsed = (perf_counter() - started) * 1000
        assert response.status_code == expected, (method, path, response.status_code, response.text)
        actual = urlsplit(path).path
        route = next(route for route in app.routes if isinstance(route, APIRoute)
                     and method in route.methods and route.path_regex.fullmatch(actual))
        records[(method.lower(), route.path)] = {'method': method, 'path': route.path,
                                                 'status': response.status_code, 'elapsed_ms': round(elapsed, 2)}
        return response.json() if response.content else None

    request('GET', '/healthz')
    login = request('POST', '/api/auth/login', {'username': 'admin', 'password': os.environ['EVOQUANT_ADMIN_PASSWORD']})
    client.headers['Authorization'] = 'Bearer ' + login['token']
    request('GET', '/api/auth/me')
    request('GET', '/api/users')
    request('POST', '/api/users', {'username': 'inventory-user', 'password': 'test-user-password'}, 201)
    request('PATCH', '/api/users/inventory-user', {'active': False})
    request('POST', '/api/data-sync/US/instruments', expected=201)
    request('POST', '/api/data-sync/US', expected=201)
    request('POST', '/api/instruments/manual', {'market': 'US', 'symbol': 'AAA'}, 201)
    request('DELETE', '/api/instruments/manual/US/AAA', expected=204)
    request('GET', '/api/data-health')
    assert request('GET', '/api/data-sync/lifecycle')['events'] == []
    request('POST', '/api/instruments/US/AAA/favorite', {}, 201)
    request('GET', '/api/instruments/page?page_size=2&q=A&favorites_only=true')
    request('DELETE', '/api/instruments/US/AAA/favorite', expected=204)
    request('GET', '/api/data-sync/jobs?summary=true&limit=1')
    snapshot = tmp_path / 'published.json'
    snapshot.write_text(json.dumps({
        'market': 'US', 'as_of_date': '2026-01-02', 'version': 'v1', 'publication_id': 'inventory',
        'robot_default': True, 'history': {'AAA': {'candles': [['2026-01-02', 100, 101, 99, 100]], 'points': []}},
    }))
    monkeypatch.setenv('EVOQUANT_TIMING_PUBLICATION', str(snapshot))
    request('GET', '/api/timing/signals')
    request('GET', '/api/timing/history/US/AAA')
    from evoquant.lab.artifacts import archive
    from evoquant.lab.control import Journal, Proposal, Ticket
    from evoquant.lab.review import Review

    monkeypatch.setenv('EVOQUANT_LAB_ROOT', str(tmp_path / 'lab'))
    monkeypatch.setenv('EVOQUANT_REVIEW_ROOT', str(tmp_path / 'review'))
    log = Journal()
    log.create(Ticket(id='api', title='契约', objective='隔离测试', track='portfolio', budget=1), 'test')
    request('GET', '/api/evaluation-audits')
    request('GET', '/api/studies')
    request('GET', '/api/studies/api')
    request('POST', '/api/studies/api/controls', {'action': 'guide', 'note': '保持风险约束'})
    from evoquant.lab.campaign import Plan, Store
    from evoquant.research.inputs import save
    plan = Plan(id='api-chain', source='timing-seed', version='v1', objective='控制回撤',
                daily_batches=10, batch_size=20)
    chain = Store(log, plan.id)
    save(chain.path, dict(plan=plan.model_dump(), status='active', day=chain.today(), slots={},
                          batches=[], revision=0, controls=[], guidance=[], source=plan.source,
                          version=plan.version, stalled=0))
    paused = request('POST', '/api/research-campaigns/api-chain/controls', {'action': 'pause'})
    assert paused['status'] == 'paused' and paused['today_used'] == 0
    version = log.start('api', Proposal(hypothesis='契约样例', formula='close'))
    artifact = archive(log.folder('api') / version, {'curve': []}, None, None)
    log.finish('api', version, {'annual': .1}, {'annual': .05}, [], '测试', artifact)
    request('GET', f'/api/studies/api/rounds/{version}')
    Review(log).record('api', version, 'test', True, '隔离测试', '2021-01-01', '2021-12-31')
    request('GET', '/api/studies/api/review')
    request('POST', '/api/studies/api/decisions', {'version': version, 'snapshot': 'test',
                                                  'action': 'reject', 'note': '测试未发布'})
    job = request('POST', '/api/data-sync/US/bars/jobs', {'mode': 'initial', 'batch_size': 4}, 201)
    request('GET', '/api/tasks')
    task = next(item for item in request('GET', '/api/tasks?kind=bar_sync') if item['resource_id'] == job['id'])
    request('GET', f"/api/tasks/{task['id']}")
    request('POST', f"/api/tasks/{task['id']}/cancel", {})
    request('POST', f"/api/tasks/{task['id']}/retry", {}, 202)
    request('GET', '/api/data-sync/bar-jobs?summary=true&limit=1')
    request('GET', f"/api/data-sync/bar-jobs/{job['id']}")
    request('POST', f"/api/data-sync/bar-jobs/{job['id']}/retry", {'batch_size': 1}, 201)
    request('GET', '/api/schedules')
    request('PATCH', '/api/schedules/US', {'enabled': False})
    anonymous = TestClient(app)
    for route in app.routes:
        if isinstance(route, APIRoute) and route.path.startswith('/api/') and route.path != '/api/auth/login':
            for method in route.methods:
                assert anonymous.request(method, route.path).status_code == 401
    request('POST', '/api/auth/logout', {})
    expected = {(method, path) for path, ops in app.openapi()['paths'].items() for method in ops}
    assert expected == set(records), f"未覆盖接口: {expected - set(records)}"
    report_path = os.environ.get('EVOQUANT_API_REPORT')
    if report_path:
        Path(report_path).write_text(json.dumps(sorted(records.values(), key=lambda r: (r['path'], r['method'])), ensure_ascii=False, indent=2))
