"""逐一验证 OpenAPI 全部操作；只使用独立测试库和确定性行情提供方。"""
from datetime import date, timedelta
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
from evoquant.services.experiments import Experiment, Experiments
from evoquant.services.paper_runtime import PaperRuntime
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
    account = request('GET', '/api/paper-accounts')[0]
    account_path = '/api/paper-accounts/' + account['key']
    assert request('GET', account_path)['day'] is None
    assert request('PATCH', account_path, {'enabled': True})['enabled']
    assert not request('PATCH', account_path, {'enabled': False})['enabled']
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
    assert request('GET', '/api/research-topics') == []
    topic = request('POST', '/api/research-topics', {'title': '课题', 'content': '研究目标'}, 201)
    path = '/api/research-topics/' + topic['id']
    request('POST', path+'/notes', {'content': '补充观察', 'reply_to': 1}, 201)
    assert len(request('GET', path)['notes']) == 2
    experiment = Experiment(id='exp_abcdeabcde12', topic_id=topic['id'], title='对照', hypothesis='成本',
                            command='python demo.py', sample='虚构样本', revision='fixture',
                            inputs={'bars': '0' * 64}, files={}, results={'metrics': {'笔数': 2}}, report='示例')
    Experiments(app.state.store).publish(experiment)
    experiments = path + '/experiments'
    assert request('GET', experiments)[0]['seq'] == 3
    assert request('GET', experiments + '/' + experiment.id)['experiment']['report'] == '示例'
    request('PATCH', account_path, {'enabled': True})
    PaperRuntime(app.state.store).tick()
    alert = request('GET', account_path)['alerts'][0]
    link = request('POST', account_path + '/alerts/' + alert['id'] + '/topic')
    assert link['topic_id'] != topic['id']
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
