"""收藏按账号持久化，覆盖全量筛选和重复操作。"""
from evoquant.api import create_app
from evoquant.domain import Market
from evoquant.services.instruments import InstrumentMaster, InstrumentRecord
from evoquant.storage import PostgreSQLStore
from test_api import TestClient


def setup_clients():
    store=PostgreSQLStore()
    InstrumentMaster(store).upsert_many([
        InstrumentRecord('AAA',Market.US,'Alpha','阿尔法','','USD','','SP500',True,1),
        InstrumentRecord('BBB',Market.US,'Beta','贝塔','','USD','','SP400',True,1),
        InstrumentRecord('000001',Market.CN,'Bank','银行','SZ','CNY','','CSI800',True,100)])
    app=create_app(store=store)
    admin=TestClient(app)
    admin.post('/api/users',json={'username':'second','password':'second-test-password'})
    other=TestClient(app)
    login=other.post('/api/auth/login',json={'username':'second','password':'second-test-password'})
    other.headers['Authorization']='Bearer '+login.json()['token']
    return store,app,admin,other


def test_favorites_persist_and_are_private():
    store,app,admin,other=setup_clients()
    path='/api/instruments/US/AAA/favorite'
    assert admin.post(path,json={}).status_code==201
    assert admin.post(path,json={}).status_code==201
    result=admin.get('/api/instruments/page?favorites_only=true').json()
    assert result['total']==1 and result['items'][0]['is_favorite']
    assert not result['items'][0]['is_manual']
    assert other.get('/api/instruments/page?favorites_only=true').json()['total']==0
    assert not other.get('/api/instruments/page?market=US').json()['items'][0]['is_favorite']
    reconnected=TestClient(create_app(store=store))
    assert reconnected.get('/api/instruments/page?favorites_only=true').json()['total']==1
    assert admin.delete(path).status_code==204
    assert admin.delete(path).status_code==204
    assert admin.get('/api/instruments/page?favorites_only=true').json()['total']==0
    assert admin.get('/api/instruments/page').json()['total']==3


def test_favorite_filters_search_market_and_pagination():
    store,app,admin,other=setup_clients()
    for market,symbol in [('US','AAA'),('US','BBB'),('CN','000001')]:
        assert admin.post(f'/api/instruments/{market}/{symbol}/favorite',json={}).status_code==201
    result=admin.get('/api/instruments/page?favorites_only=true&page_size=1&page=2&market=US').json()
    assert result['total']==2 and result['pages']==2
    assert result['items'][0]['symbol']=='BBB'
    result=admin.get('/api/instruments/page?favorites_only=true&q=银行').json()
    assert result['total']==1 and result['items'][0]['market']=='CN'
    assert other.delete('/api/instruments/US/AAA/favorite').status_code==204
    assert admin.get('/api/instruments/page?favorites_only=true').json()['total']==3
    assert admin.post('/api/instruments/US/MISSING/favorite',json={}).status_code==404


def test_favorite_routes_require_login():
    from fastapi.testclient import TestClient as AnonymousClient
    client=AnonymousClient(create_app(store=PostgreSQLStore()))
    assert client.post('/api/instruments/US/AAA/favorite',json={}).status_code==401
    assert client.delete('/api/instruments/US/AAA/favorite').status_code==401
