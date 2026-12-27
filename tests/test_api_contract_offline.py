"""无需数据库即可运行的 API 契约检查。"""
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from evoquant import __version__
from evoquant.api import create_app
from evoquant.routes.dependencies import _store


class ApiContractTests(unittest.TestCase):
    def setUp(self):
        # 业务契约测试隔离认证；真实权限流程由 test_auth.py 覆盖。
        auth = patch('evoquant.services.auth.AuthService')
        service = auth.start().return_value
        service.current.return_value = {'username': 'admin', 'role': 'admin'}
        self.addCleanup(auth.stop)

    def test_openapi_uses_package_version(self):
        self.assertEqual(create_app().openapi()["info"]["version"], __version__)

    def test_only_bar_sync_tasks_are_exposed(self):
        paths = create_app().openapi()['paths']
        for action in ('cancel', 'retry'):
            responses = paths['/api/tasks/{task_id}/' + action]['post']['responses']
            self.assertNotIn('410', responses)
            self.assertIn('404', responses)
        self.assertIn('400', paths['/api/tasks/{task_id}/retry']['post']['responses'])
        client = TestClient(create_app(store=object()), headers={'Authorization': 'Bearer contract-test'})
        for kind in ('signal_scan', 'backtest'):
            self.assertEqual(client.get('/api/tasks', params={'kind': kind}).status_code, 422)

    def test_retired_routes_return_404_without_database_access(self):
        app = create_app(store=object())
        client = TestClient(app, headers={"Authorization": "Bearer contract-test"})
        paths = app.openapi()["paths"]
        for method, path in (("GET", "/api/audit-events"), ("GET", "/api/studies"),
                             ("GET", "/api/timing/signals"), ("GET", "/api/evaluation-audits"),
                             ("GET", "/api/timing/history/US/AAA"), ("GET", "/api/dashboard"),
                             ("GET", "/api/instruments"), ("POST", "/api/backtests/signal"),
                             ("GET", "/api/strategy-templates"), ("GET", "/api/strategies"),
                             ("GET", "/api/strength/US"), ("GET", "/api/strength/comparison"),
                             ("GET", "/api/timing/watch"), ("POST", "/api/timing/watch"),
                             ("DELETE", "/api/timing/watch/US/AAA"),
                             ("GET", "/api/instruments/US/AAA/indicators"), ("POST", "/api/instruments/rsi"),
                             ("GET", "/api/timing/experiments"),
                             ("GET", "/api/timing/experiments/old/symbols"),
                             ("GET", "/api/timing/experiments/old/symbols/AAPL"),
                             ("GET", "/api/backtest-runs"), ("POST", "/api/signals/scan-jobs")):
            with self.subTest(path=path):
                self.assertNotIn(path, paths)
                self.assertEqual(client.request(method, path).status_code, 404)
        self.assertIn("/api/instruments/page", paths)
        self.assertIn("/api/research-topics", paths)
        self.assertNotIn("/api/strength/{market}", paths)
        self.assertNotIn("/api/instruments/{market}/{symbol}/indicators", paths)
        self.assertNotIn("include_rsi", {p["name"] for p in paths["/api/instruments/page"]["get"]["parameters"]})
        params = {p["name"] for p in paths["/api/instruments/page"]["get"]["parameters"]}
        self.assertTrue(params.isdisjoint({"include_signals", "signal", "history_only"}))
        schemas = app.openapi()["components"]["schemas"]
        self.assertFalse(any(key.startswith(("Strength", "TimingWatch", "InstrumentRsi")) for key in schemas))

    def test_health_and_schema_do_not_connect_to_database(self):
        with patch("evoquant.routes.dependencies.PostgreSQLStore", side_effect=AssertionError("unexpected DB")):
            client = TestClient(create_app(), headers={"Authorization": "Bearer contract-test"})
            self.assertEqual(client.get("/healthz").json(), {"status": "ok"})
            self.assertEqual(client.get("/openapi.json").status_code, 200)

    def test_store_initialized_only_once(self):
        with patch("evoquant.routes.dependencies.PostgreSQLStore") as factory:
            app = create_app()
            factory.assert_not_called()
            self.assertIs(_store(app), _store(app))
            factory.assert_called_once_with()

    def test_unsupported_schedule_returns_client_error(self):
        with patch("evoquant.routes.dependencies.PostgreSQLStore", side_effect=AssertionError("unexpected DB")):
            response = TestClient(create_app(store=object()), headers={"Authorization": "Bearer contract-test"}).patch("/api/schedules/CRYPTO", json={"enabled": True})
        self.assertEqual(response.status_code, 400)
        self.assertIn("not supported", response.json()["detail"])



if __name__ == "__main__":
    unittest.main()
