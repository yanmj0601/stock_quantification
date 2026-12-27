import os
from fastapi.testclient import TestClient
import pytest
from evoquant.api import create_app
from evoquant.storage import PostgreSQLStore


@pytest.fixture
def pool_client():
    store = PostgreSQLStore()
    with store.connection() as conn:
        conn.executemany('INSERT INTO instruments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', [
            ('AAA', 'US', 'Apple', '苹果', 'NASDAQ', 'USD', 'Tech', 'SP500', 1, 1, ''),
            ('BBB', 'US', 'Bank', '银行', 'NYSE', 'USD', 'Finance', 'SP500', 1, 1, ''),
            ('A_A', 'US', 'Percent 100%', '百分号', 'NYSE', 'USD', 'Other', 'SP500', 1, 1, ''),
            ('AAA', 'CN', 'China Apple', '中国苹果', 'SH', 'CNY', 'Tech', 'CSI300', 1, 100, ''),
        ])
        conn.executemany('INSERT INTO market_bars VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', [
            ('AAA', 'US', '2026-01-01', 10, 10, 10, 10, 100, 1000, 1, 0, 0, 0, 'test', ''),
            ('AAA', 'US', '2026-01-02', 10, 10, 10, 10, 100, 1000, 1, 0, 0, 0, 'test', ''),
            ('AAA', 'CN', '2026-01-03', 10, 10, 10, 10, 100, 1000, 1, 0, 0, 0, 'test', ''),
        ])
    client = TestClient(create_app(store=store))
    login = client.post('/api/auth/login', json={'username': 'admin', 'password': os.environ['EVOQUANT_ADMIN_PASSWORD']})
    client.headers['Authorization'] = 'Bearer ' + login.json()['token']
    return client


def test_page_boundaries_and_market_specific_bar_counts(pool_client):
    first = pool_client.get('/api/instruments/page?page_size=2')
    assert first.status_code == 200
    payload = first.json()
    assert (payload['total'], payload['pages'], payload['page'], payload['page_size']) == (4, 2, 1, 2)
    assert [(r['market'], r['symbol']) for r in payload['items']] == [('CN', 'AAA'), ('US', 'AAA')]
    assert [r['bar_count'] for r in payload['items']] == [1, 2]
    assert payload['items'][1]['latest_session'] == '2026-01-02'
    second = pool_client.get('/api/instruments/page?page=2&page_size=2').json()
    assert [r['symbol'] for r in second['items']] == ['A_A', 'BBB']
    assert all(r['bar_count'] == 0 and r['latest_session'] is None for r in second['items'])
    assert pool_client.get('/api/instruments/page?page=3&page_size=2').json()['items'] == []


@pytest.mark.parametrize('query, market, expected', [
    ('苹果', 'US', ['AAA']), ('  bank  ', 'US', ['BBB']), ('tech', 'US', ['AAA']),
    ('%', 'US', ['A_A']), ('_', 'US', ['A_A']), ('CSI300', 'CN', ['AAA']), ('missing', 'US', []),
])
def test_search_filters_entire_universe(pool_client, query, market, expected):
    result = pool_client.get('/api/instruments/page', params={'q': query, 'market': market, 'page_size': 1})
    assert result.status_code == 200
    assert [r['symbol'] for r in result.json()['items']] == expected
    assert result.json()['total'] == len(expected)


@pytest.mark.parametrize('params', [{'page': 0}, {'page_size': 0}, {'page_size': 201}, {'q': 'a' * 101}])
def test_invalid_pagination_parameters(pool_client, params):
    assert pool_client.get('/api/instruments/page', params=params).status_code == 422


def test_stock_pool_returns_membership_without_cached_indicators(pool_client):
    items = pool_client.get('/api/instruments/page?page_size=2').json()['items']
    assert [item['index_membership'] for item in items] == ['CSI300', 'SP500']
    assert all({'rsi12', 'rsi_as_of_date', 'bars'}.isdisjoint(item) for item in items)
