"""模拟运行使用固定行情和独立数据库，不向任何外部服务发送指令。"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
import os
from threading import Event

from fastapi.testclient import TestClient
import pytest

from evoquant.api import create_app
from evoquant.services import paper_runtime
from evoquant.services.paper_ledger import settle, instructions
from evoquant.services.paper_reports import PaperReports
from evoquant.services.paper_runtime import PaperRuntime
from evoquant.storage import PostgreSQLStore
from evoquant.strategies import CATALOG

KEY = 'pair-v1'
SPEC = CATALOG[KEY]


def at(day: int, hour: int = 23) -> datetime:
    return datetime(2026, 1, day, hour, tzinfo=timezone.utc)


def seed(store, day, price=100, close=100, symbols=('AAPL', 'MSFT'), hour=22):
    with store.connection() as conn:
        for symbol in symbols:
            stamp = at(day, hour).isoformat()
            conn.execute("""INSERT INTO instruments VALUES (?,'US',?,?,'TEST','USD','','',1,1,?)
                            ON CONFLICT DO NOTHING""", (symbol, symbol, symbol, stamp))
            conn.execute("""INSERT INTO market_bars VALUES
                (?,'US',?,?,?,?,?,10000,1000000,1,0,0,0,'fixture',?)
                ON CONFLICT (symbol,market,session) DO UPDATE SET updated_at=excluded.updated_at""",
                         (symbol, stamp[:10], price, max(price, close), min(price, close), close, stamp))


def test_independent_accounts_fills_returns_and_restart(monkeypatch):
    store = PostgreSQLStore()
    other = replace(SPEC, key='another-v1', capital=50_000)
    monkeypatch.setitem(CATALOG, other.key, other)
    for day in [5, 6, 7]:
        seed(store, day, 100 if day == 5 else 101, 100 if day == 5 else 105)
    runner = PaperRuntime(store)
    read = PaperReports(store)
    for key in (KEY, other.key):
        runner.switch(key, True, 'admin', at(5))
    runner.tick(at(5))
    first = read.detail(KEY, None, None)['day']
    assert first['fills'] == [] and [o['quantity'] for o in first['orders']] == [450, 450]
    runner.switch(other.key, False, 'admin', at(6, 10))
    PaperRuntime(store).tick(at(6))
    PaperRuntime(store).tick(at(6))
    report = read.detail(KEY, None, 'AAPL')
    day = report['day']
    assert len(report['curve']) == len(report['candles']) == len(report['fills']) == 2
    assert day['positions']['AAPL']['quantity'] == 450
    assert day['cash'] == pytest.approx(9054.54)
    assert day['equity'] == 103554.54 and day['daily_pnl'] == 3554.54
    assert day['daily_return'] == pytest.approx(.0355454)
    assert day['fills'][0]['price'] == 101 and day['fills'][0]['decision'] == '2026-01-05'
    assert read.detail(KEY, at(5).date(), None)['day'] == first
    assert read.account(other.key)['equity'] == 50000
    assert read.account(other.key)['last_session'] == '2026-01-05'
    runner.switch(other.key, True, 'admin', at(7))
    runner.tick(at(7))
    runner.tick(at(7))
    second = read.detail(other.key, None, None)
    assert not second['fills'] and second['day']['orders'] and len(second['curve']) == 3
    assert read.account(KEY)['account_id'] != second['account']['account_id']


def test_wait_for_market_and_trading_calendar(monkeypatch):
    store = PostgreSQLStore()
    runner, read = PaperRuntime(store), PaperReports(store)
    runner.switch(KEY, True, 'admin', at(9))
    seed(store, 9, symbols=['AAPL'])
    runner.tick(at(10))
    assert read.account(KEY)['status'] == 'waiting'
    seed(store, 9, symbols=['MSFT'], hour=14)
    runner.tick(at(10))
    assert read.account(KEY)['last_session'] is None
    seed(store, 9)
    runner.tick(at(10))
    runner.tick(at(11))
    assert read.account(KEY)['last_session'] == '2026-01-09'
    seed(store, 12)
    def crash(*args):
        raise RuntimeError('模拟异常')
    with monkeypatch.context() as patch:
        patch.setattr(paper_runtime, 'run_strategy', crash)
        runner.tick(at(12))
        assert read.account(KEY)['status'] == 'error'
        assert not read.detail(KEY, None, None)['fills']
    runner.switch(KEY, True, 'admin', at(12))
    runner.tick(at(12))
    assert len(read.detail(KEY, None, None)['fills']) == 2


def test_pause_fences_concurrent_and_late_worker(monkeypatch):
    store = PostgreSQLStore()
    seed(store, 5)
    runner, read = PaperRuntime(store), PaperReports(store)
    runner.switch(KEY, True, 'admin', at(5))
    entered, release = Event(), Event()
    def block(*args):
        entered.set()
        assert release.wait(10)
        return []
    monkeypatch.setattr(paper_runtime, 'run_strategy', block)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(runner.tick, at(5))
        assert entered.wait(5)
        pool.submit(runner.tick, at(5)).result(timeout=4)
        runner.switch(KEY, False, 'admin', at(5))
        release.set()
        first.result()
    assert read.account(KEY)['status'] == 'paused'
    assert read.detail(KEY, None, None)['day'] is None
    runner.switch(KEY, True, 'admin', at(5))
    with store.connection() as conn:
        conn.execute("UPDATE paper_accounts SET attempt='lost',lease_until=?", (at(5, 22).isoformat(),))
    runner.tick(at(5))
    assert read.account(KEY)['last_session'] == '2026-01-05'
    monkeypatch.setitem(CATALOG, KEY, replace(SPEC, capital=2))
    runner.tick(at(6))
    assert not read.account(KEY)['available']
    with pytest.raises(RuntimeError):
        runner.switch(KEY, True, 'admin', at(6))


def test_cash_limit_suspension_cost_and_exit():
    bars = {s: dict(open=100, close=110, volume=10, suspended=False, limit_up=False,
                    limit_down=False, split=0, dividend=0) for s in SPEC.symbols}
    lots = dict(AAPL=100, MSFT=100)
    day = settle(SPEC, '2026-01-05', None, bars, lots, False)
    day['orders'] = [dict(symbol='AAPL', quantity=1100, reason='建仓')]
    bars['AAPL']['suspended'] = True
    assert not settle(SPEC, '2026-01-06', day, bars, lots, True)['fills']
    bars['AAPL']['suspended'] = False
    buy = settle(SPEC, '2026-01-06', day, bars, lots, True)
    assert buy['cash'] == 9955 and buy['fills'][0]['quantity'] == 900
    assert buy['positions']['AAPL']['profit'] == 8955
    buy['orders'] = [dict(symbol='AAPL', quantity=-900, reason='平仓')]
    bars['AAPL'].update(open=110, dividend=1)
    sell = settle(SPEC, '2026-01-07', buy, bars, lots, True)
    assert sell['positions'] == {} and sell['realized'] == 8905.50
    assert sell['equity'] == sell['cash'] == 109805.5
    for qty in (-100, 1, 0):
        with pytest.raises(ValueError):
            instructions(SPEC, [dict(symbol='AAPL', quantity=qty, reason='无效指令')], {}, lots)


def test_api_permissions_and_report():
    store = PostgreSQLStore()
    client = TestClient(create_app(store))
    path = '/api/paper-accounts/' + KEY
    def login(name, password):
        token = client.post('/api/auth/login', json=dict(username=name, password=password)).json()['token']
        client.headers['Authorization'] = 'Bearer ' + token
    login('admin', os.environ['EVOQUANT_ADMIN_PASSWORD'])
    assert client.patch(path, json=dict(enabled=True, module='x')).status_code == 422
    assert client.patch(path+'-missing', json=dict(enabled=True)).status_code == 404
    assert client.get(path+'?symbol=unknown').status_code == 400
    assert client.get(path+'?session=2026-01-05').status_code == 404
    client.post('/api/users', json=dict(username='viewer', password='test-only-secret'))
    login('viewer', 'test-only-secret')
    assert client.patch(path, json=dict(enabled=True)).status_code == 403
    seed(store, 5)
    runner = PaperRuntime(store)
    runner.switch(KEY, True, 'admin', at(5))
    runner.tick(at(5))
    result = client.get(path+'?session=2026-01-05&symbol=MSFT').json()
    assert result['day']['orders'] and result['candles'][0]['open'] == 100
    assert 'module' not in result['account']


def test_resume_after_the_open_does_not_backdate_an_order():
    store = PostgreSQLStore()
    runtime, reports = PaperRuntime(store), PaperReports(store)
    seed(store, 5)
    seed(store, 6, price=125, close=122)
    runtime.switch(KEY, True, 'admin', at(5))
    runtime.tick(at(5))
    runtime.switch(KEY, False, 'admin', at(6, 10))
    runtime.switch(KEY, True, 'admin', at(6, 16))
    runtime.tick(at(6))
    day = reports.detail(KEY, None, None)['day']
    assert not day['fills'] and not day['positions']
    assert day['orders'] and '旧指令失效' in day['notices'][0]


def test_wait_for_maintenance_and_use_only_confirmed_inputs(monkeypatch):
    store = PostgreSQLStore()
    runtime, reports = PaperRuntime(store), PaperReports(store)
    monkeypatch.setitem(CATALOG, KEY, replace(SPEC, lookback=2))
    seed(store, 5)
    seed(store, 6)
    seed(store, 7, price=50, close=50)
    runtime.switch(KEY, True, 'admin', at(6))
    with store.connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(?))", ('evoquant:maintenance:US',))
        runtime.tick(at(6))
        assert reports.account(KEY)['status'] == 'waiting'
    def decide(spec, context):
        assert [b['session'] for b in context['history']['AAPL']] == ['2026-01-05', '2026-01-06']
        return []
    monkeypatch.setattr(paper_runtime, 'run_strategy', decide)
    runtime.tick(at(6))
    assert reports.account(KEY)['last_session'] == '2026-01-06'
    runtime.tick(at(7))
    assert reports.account(KEY)['status'] == 'waiting'
    assert reports.account(KEY)['last_session'] == '2026-01-06'
