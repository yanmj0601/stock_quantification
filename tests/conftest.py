"""数据库测试使用显式配置的数据库，并为每个测试创建独立 schema。"""
import os
from uuid import uuid4
from weakref import WeakSet

import psycopg2
from psycopg2 import sql
from psycopg2.extensions import make_dsn, parse_dsn
import pytest

from evoquant.storage import PostgreSQLStore


@pytest.fixture(autouse=True)
def isolated_postgres_schema(monkeypatch):
    monkeypatch.setenv('EVOQUANT_ADMIN_PASSWORD', 'integration-test-password')
    test_dsn = None
    schema = "test_" + uuid4().hex
    admin = None
    stores = WeakSet()

    def connect_isolated(store):
        nonlocal admin, test_dsn
        stores.add(store)
        if admin is None:
            test_dsn = os.environ.get("EVOQUANT_TEST_DB_URL")
            if not test_dsn:
                pytest.skip("Set EVOQUANT_TEST_DB_URL to run PostgreSQL integration tests")
            params = parse_dsn(test_dsn)
            if (not params.get('dbname') or params['dbname'] == 'evoquant'
                    or params.get('user', os.getenv('PGUSER')) == 'stock_quantification_app'):
                raise ValueError('请显式指定测试库，禁止使用业务库或业务账号')
            admin = psycopg2.connect(test_dsn)
            admin.autocommit = True
            with admin.cursor() as cursor:
                cursor.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        return psycopg2.connect(make_dsn(test_dsn, options=f"-c search_path={schema}"))

    monkeypatch.setattr(PostgreSQLStore, "_connect", connect_isolated)
    try:
        yield
    finally:
        for store in stores:
            store.close()
        if admin is not None:
            try:
                with admin.cursor() as cursor:
                    cursor.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
            finally:
                admin.close()


@pytest.fixture(autouse=True)
def offline_sina_names(monkeypatch):
    """常规测试不请求外部名称源；专项测试显式注入固定返回值。"""
    from evoquant.providers.sina_names import SinaNameProvider
    monkeypatch.setattr(SinaNameProvider, 'fetch_names', lambda self, symbols: {})
