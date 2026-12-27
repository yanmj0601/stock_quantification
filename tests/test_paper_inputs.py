"""验证动态池独立历史与原主档使用同一个回放、模拟输入口径。"""
from dataclasses import replace
from datetime import date

import pytest

from evoquant.services.paper_replay import replay, verify_account
from evoquant.services.paper_runtime import PaperRuntime, definition
from evoquant.services.paper_reports import PaperReports
from evoquant.storage import PostgreSQLStore, loads
from evoquant.strategies import CATALOG
from test_paper import SPEC, at, seed


def setup_account(store, monkeypatch):
    spec = replace(SPEC, key='pinned-v1', us_security_ids=(('MSFT', 'S1'),), lookback=2)
    monkeypatch.setitem(CATALOG, spec.key, spec)
    for day in (5, 6, 7):
        seed(store, day, symbols=['AAPL'])
        with store.connection() as conn:
            conn.execute("""INSERT INTO us_prices VALUES
                         ('S1',?,'MSFT',100,100,100,100,50,50,50,50,2000,200000,'longbridge',?)""",
                         (str(at(day).date()), at(day).isoformat()))
    with store.connection() as conn:
        conn.execute("""INSERT INTO us_history_state VALUES
                        ('S1','MSFT','2026-01-07','final','ok',1,'{}',?)""", (at(7).isoformat(),))
    return spec


def test_pinned_prices_match_replay_and_export(monkeypatch, tmp_path):
    from tools.replay_strategy import main
    store = PostgreSQLStore()
    spec = setup_account(store, monkeypatch)
    assert 'us_security_ids' not in definition(SPEC)
    target = tmp_path/'frozen.jsonl'
    args = ['freeze', spec.key, '--start', '2026-01-05', '--end', '2026-01-07', '--output', str(target)]
    assert main(args) == 0
    with pytest.raises(SystemExit):
        main(args)
    rows = [loads(s) for s in target.read_text().splitlines()]
    assert rows[0]['signal_bars']['MSFT']['close'] == 50
    assert rows[0]['bars']['MSFT']['close'] == 100
    assert rows[0]['us_security_ids'] == {'MSFT': 'S1'}
    runtime = PaperRuntime(store)
    runtime.switch(spec.key, True, 'owner', at(6))
    runtime.tick(at(6))
    runtime.tick(at(7))
    with store.connection() as conn:
        days = [loads(r[0]) for r in conn.execute('SELECT snapshot FROM paper_days ORDER BY session').fetchall()]
    assert len(days) == 2
    assert days == list(replay(spec, rows))
    assert days[-1]['positions']['MSFT']['quantity'] == 450
    assert verify_account(store, spec.key)['verified'] == 2
    rows[0]['us_security_ids']['MSFT'] = 'S2'
    with pytest.raises(ValueError, match='证券编号'):
        list(replay(spec, rows))


def test_pinned_data_never_falls_back_to_reused_symbol(monkeypatch):
    store = PostgreSQLStore()
    spec = setup_account(store, monkeypatch)
    for day in (5, 6):
        seed(store, day, symbols=['MSFT'])
    with store.connection() as conn:
        conn.execute("UPDATE us_history_state SET state='failed'")
    runtime, reports = PaperRuntime(store), PaperReports(store)
    runtime.switch(spec.key, True, 'owner', at(6))
    runtime.tick(at(6))
    assert reports.account(spec.key)['status'] == 'waiting'
    with store.connection() as conn:
        conn.execute("UPDATE us_history_state SET state='ok'")
        conn.execute("UPDATE us_prices SET security_id='S2' WHERE session='2026-01-06'")
    runtime.tick(at(6))
    assert reports.account(spec.key)['status'] == 'waiting'
    assert reports.account(spec.key)['last_session'] is None
    from evoquant.services.paper_inputs import frozen_rows
    with pytest.raises(RuntimeError, match='MSFT'):
        frozen_rows(store, spec, date(2026, 1, 5), date(2026, 1, 7))
    with pytest.raises(ValueError, match='证券编号'):
        replace(spec, us_security_ids=(('MSFT', 'unverified:S1'),))
