from contextlib import contextmanager
import sqlite3
import pytest
from evoquant.storage import PostgreSQLStore

from fastapi.testclient import TestClient
from evoquant.api import create_app


class AuthStore:
    def __init__(self):
        self.conn = sqlite3.connect(':memory:', check_same_thread=False)
        self.conn.row_factory = sqlite3.Row

    @contextmanager
    def connection(self):
        with self.conn:
            yield self.conn


@pytest.mark.parametrize("store_factory", [AuthStore, PostgreSQLStore])
def test_auth_access_and_admin_user_management(monkeypatch, store_factory):
    monkeypatch.setenv('EVOQUANT_ADMIN_PASSWORD', 'test-admin-password')
    store = store_factory()
    client = TestClient(create_app(store=store))
    assert client.get('/api/research-topics').status_code == 401
    assert client.post('/api/auth/login', json={'username': 'admin', 'password': 'wrong'}).status_code == 401
    login = client.post('/api/auth/login', json={'username': 'admin', 'password': 'test-admin-password'})
    assert login.status_code == 200
    token = login.json()['token']
    client.headers['Authorization'] = f'Bearer {token}'
    assert client.get('/api/auth/me').json()['role'] == 'admin'
    created = client.post('/api/users', json={'username': 'researcher', 'password': 'user-password'})
    assert created.status_code == 201
    assert 'password_hash' not in created.json()
    assert client.post('/api/users', json={'username': 'researcher', 'password': 'user-password'}).status_code == 409
    assert len(client.get('/api/users').json()) == 2
    other = TestClient(create_app(store=store))
    user_login = other.post('/api/auth/login', json={'username': 'researcher', 'password': 'user-password'})
    other.headers['Authorization'] = 'Bearer ' + user_login.json()['token']
    assert other.get('/api/users').status_code == 403
    assert other.post('/api/users', json={'username': 'intruder', 'password': 'user-password'}).status_code == 403
    assert client.patch('/api/users/researcher', json={'active': False}).status_code == 200
    assert other.get('/api/auth/me').status_code == 401
    assert client.patch('/api/users/admin', json={'active': False}).status_code == 400
    assert client.post('/api/auth/logout', json={}).status_code == 200
    assert client.get('/api/auth/me').status_code == 401
    with store.connection() as conn:
        assert all(row['password_hash'] != 'test-admin-password' for row in conn.execute('SELECT * FROM users').fetchall())


def test_expired_tokens_cors_and_persisted_admin(monkeypatch):
    monkeypatch.setenv('EVOQUANT_ADMIN_PASSWORD', 'test-admin-password')
    store = AuthStore()
    client = TestClient(create_app(store=store))
    response = client.get('/api/auth/me', headers={'Origin': 'http://localhost:5173'})
    assert response.status_code == 401
    assert response.headers.get('access-control-allow-origin') == 'http://localhost:5173'
    login = client.post('/api/auth/login', json={'username': 'admin', 'password': 'test-admin-password'})
    client.headers['Authorization'] = 'Bearer ' + login.json()['token']
    with store.connection() as conn:
        conn.execute('UPDATE user_sessions SET expires_at = 0')
    assert client.get('/api/auth/me').status_code == 401
    monkeypatch.setenv('EVOQUANT_ADMIN_PASSWORD', 'different-bootstrap-password')
    restarted = TestClient(create_app(store=store))
    assert restarted.post('/api/auth/login', json={'username': 'admin', 'password': 'test-admin-password'}).status_code == 200
    assert restarted.post('/api/auth/login', json={'username': 'admin', 'password': 'different-bootstrap-password'}).status_code == 401
