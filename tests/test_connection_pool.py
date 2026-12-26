from concurrent.futures import ThreadPoolExecutor
import threading
from unittest.mock import Mock
import pytest
from evoquant.storage import PostgreSQLStore


@pytest.fixture
def store(monkeypatch):
    monkeypatch.setattr(PostgreSQLStore, 'initialize', lambda self: None)
    result = PostgreSQLStore('test-dsn')
    yield result
    if hasattr(result, 'close'):
        result.close()


def test_reuses_connection_and_rolls_back_failed_operation(store, monkeypatch):
    raw = Mock(closed=0)
    connect = Mock(return_value=raw)
    monkeypatch.setattr(store, '_connect', connect)
    with store.connection():
        pass
    with pytest.raises(ValueError):
        with store.connection():
            raise ValueError('failed operation')
    with store.connection():
        pass
    assert connect.call_count == 1
    assert raw.commit.call_count == 2
    assert raw.rollback.call_count >= 1
    store.close()
    raw.close.assert_called_once()


def test_concurrent_transactions_use_distinct_connections(store, monkeypatch):
    connections = []
    barrier = threading.Barrier(2)
    def connect():
        conn = Mock(closed=0)
        connections.append(conn)
        return conn
    monkeypatch.setattr(store, '_connect', connect)
    def run():
        with store.connection() as wrapped:
            barrier.wait(timeout=5)
            return id(wrapped.raw_conn)
    with ThreadPoolExecutor(max_workers=2) as executor:
        ids = list(executor.map(lambda _: run(), range(2)))
    assert len(set(ids)) == 2
    with store.connection():
        pass
    assert len(connections) == 2


def test_discards_broken_connections_and_releases_capacity(store, monkeypatch):
    first, second = Mock(closed=0), Mock(closed=0)
    first.rollback.side_effect = RuntimeError('broken connection')
    connect = Mock(side_effect=[first, second])
    monkeypatch.setattr(store, '_connect', connect)
    with pytest.raises(ValueError, match='original failure'):
        with store.connection():
            raise ValueError('original failure')
    with store.connection():
        pass
    assert connect.call_count == 2
    first.close.assert_called_once()


def test_closed_pool_rejects_new_work(store):
    store.close()
    with pytest.raises(RuntimeError, match='closed'):
        with store.connection():
            pass


def test_configured_pool_limit_blocks_then_reuses_connection(monkeypatch):
    monkeypatch.setenv('EVOQUANT_DB_POOL_SIZE', '1')
    monkeypatch.setattr(PostgreSQLStore, 'initialize', lambda self: None)
    store = PostgreSQLStore('test-dsn')
    raw = Mock(closed=0)
    connect = Mock(return_value=raw)
    monkeypatch.setattr(store, '_connect', connect)
    entered, release, second_entered = threading.Event(), threading.Event(), threading.Event()
    def first():
        with store.connection():
            entered.set()
            assert release.wait(timeout=5)
    def second():
        with store.connection():
            second_entered.set()
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            one = executor.submit(first)
            assert entered.wait(timeout=5)
            two = executor.submit(second)
            assert not second_entered.wait(timeout=.05)
            release.set()
            one.result(timeout=5); two.result(timeout=5)
        assert connect.call_count == 1
    finally:
        release.set(); store.close()


def test_released_handle_cannot_close_connection_borrowed_by_another_request(store, monkeypatch):
    raw = Mock(closed=0)
    monkeypatch.setattr(store, '_connect', lambda: raw)
    with store.connection() as old:
        pass
    with store.connection():
        with pytest.raises(RuntimeError, match='closed'):
            old.close()
        raw.close.assert_not_called()
