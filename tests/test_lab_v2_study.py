"""验证 V2 真实驱动提案、分派、归档和择优，不改变旧课题。"""
import json

import numpy as np
import pandas as pd
import pytest

from evoquant.lab.agents import propose
from evoquant.lab.artifacts import read_round
from evoquant.lab.control import Journal, Proposal, Ticket
from evoquant.lab.data import Panel
from evoquant.lab.evaluation_v2.study import (V2Engine, V2Ticket, complete, context_for,
                                                protocol_for)
from evoquant.lab.runner import Engine, protocol


def setup_study(tmp_path, budget=3):
    log = Journal(tmp_path)
    ticket = V2Ticket(id='new', title='测试', track='timing', objective='趋势', budget=budget,
                      evaluation='v2')
    log.create(ticket, 'prices')
    with log.edit('new') as s:
        s['protocol'] = protocol_for(s)
    return log


def trial(log, total, annual=.09, passed=True, risk=55.):
    idea = Proposal(hypothesis='实验', formula=f"mean(close,{log.raw('new')['used']+1})")
    version = log.start('new', idea)
    metrics = dict(annual=annual, trend_capture=.99, turnover=35., trend_net_20=.002,
                   median_dd=.5, stock_wins=1100, relative_wins=2, upside_capture=.65, max_drawdown=.2)
    profile = dict(total=total, qualified=passed, reasons=[] if passed else ['趋势卖出净损失'],
                   metrics=metrics, dimensions={'风险控制': risk, '动态仓位': 41.}, checks={},
                   sales={'20': {'trend': {'count': 100}}}, path_digest=version)
    doc = dict(metrics=metrics, baseline=dict(annual=.07), evaluation_v2=profile)
    complete(log, 'new', version, doc, 'hash')
    return version


def test_rank_by_v2_only_after_gates_and_early_stop(tmp_path):
    log = setup_study(tmp_path)
    winner = trial(log, 60)
    trial(log, 59, annual=.15)
    trial(log, 98, annual=.21, passed=False)
    state = log.read('new')
    assert state['selected'] == winner and state['status'] == 'locked'
    assert state['stale'] == 2
    assert '动态仓位' in state['context']
    assert any('V2' in e['summary'] for e in state['events'] if e['kind'] == 'result')


def test_v2_tie_break_and_no_promotion(tmp_path):
    log = setup_study(tmp_path, 2)
    trial(log, 60)
    assert trial(log, 60, risk=61.) == log.raw('new')['selected']
    log = setup_study(tmp_path/'other', 1)
    trial(log, 85, passed=False)
    assert log.raw('new')['status'] == 'no_candidate'


def test_v2_context_keeps_best_and_feedback_isolated_from_legacy(tmp_path):
    log = setup_study(tmp_path, 6)
    old = Ticket(id='old', title='旧版', track='timing', objective='旧版', budget=1)
    log.create(old, 'prices')
    with log.edit('old') as s:
        s['memory'].append('隐藏的旧课题记录')
    first = trial(log, 63)
    for _ in range(3):
        trial(log, 40, passed=False)
    log.control('new', 'guide', '减少无谓换手', 'tester')
    seen = []

    def model(role, context):
        seen.append(role)
        assert '隐藏的旧课题记录' not in context
        assert '减少无谓换手' in context and first in context
        assert '动态仓位' in context and '趋势卖出净损失' in context
        return '{"hypothesis":"下一轮","formula":"0.5"}' if role == 'engineer' else '摘要'

    assert propose(log, 'new', model).formula == '0.5'
    assert len(seen) == 4
    assert context_for(log.read('old')) == log.read('old')['context']
    assert protocol_for(log.raw('old')) == protocol()
    assert protocol_for(log.raw('new')) != protocol()
    with pytest.raises(ValueError):
        V2Ticket(**dict(old.model_dump(), evaluation='v2', track='portfolio'))


def test_engine_freezes_v2_and_rejects_wrong_protocol(tmp_path, monkeypatch):
    from evoquant.lab.evaluation_v2 import study

    rng = np.random.default_rng(7)
    days = pd.date_range('2010-01-01', periods=420).strftime('%Y-%m-%d')
    close = pd.DataFrame(np.exp(rng.normal(.001, .025, (420, 9)).cumsum(axis=0)), index=days,
                         columns=list('ABCDEFGHI'))
    spy = close.A
    panel = Panel(close.shift().fillna(1), close, close, close, close, spy, spy, spy)
    log = Journal(tmp_path)
    engine = V2Engine.__new__(V2Engine)
    engine.root, engine.history, engine.identity = tmp_path, None, 'prices'
    engine.panel, engine.baselines, engine._reference = panel, {}, (close > close.shift()).astype(float)
    monkeypatch.setattr(study, 'snapshot', lambda *_: 'prices')
    ticket = V2Ticket(id='new', title='测试', track='timing', objective='趋势', budget=2,
                      evaluation='v2')
    engine.register(log, ticket)
    idea = Proposal(hypothesis='动量', formula='where(close>mean(close,5),1,0)')
    with pytest.raises(RuntimeError):
        Engine.execute(engine, log, 'new', idea)
    assert not log.raw('new')['used']
    v = engine.execute(log, 'new', idea)
    d = read_round(log, 'new', v)
    assert d['evaluation_v2']['total'] is not None
    assert d['evaluation_v2']['total'] == log.read('new')['rounds'][0]['v2']['total']
    assert d['evaluation_v2']['metrics']['annual'] == d['metrics']['annual']
    assert log.read('new')['rounds'][0]['qualified'] == d['evaluation_v2']['qualified']
    json.dumps(d, allow_nan=False)
    with log.edit('new') as s:
        s['protocol'] = 'wrong'
    with pytest.raises(RuntimeError):
        engine.execute(log, 'new', idea)
    assert log.raw('new')['used'] == 1


def test_cli_auto_uses_v2_feedback_across_resume(tmp_path, monkeypatch):
    from argparse import Namespace
    from tools import run_research_study as driver
    from evoquant.lab.evaluation_v2 import study

    target = Journal(tmp_path)
    monkeypatch.setenv('EVOQUANT_LAB_ROOT', str(tmp_path))
    days = pd.date_range('2010-01-01', periods=420).strftime('%Y-%m-%d')
    prices = pd.DataFrame(np.exp(np.random.default_rng(8).normal(.001, .025, (420, 9)).cumsum(axis=0)),
                          index=days, columns=list('ABCDEFGHI'))

    def init(self, root, history):
        self.root, self.history, self.identity = root, history, 'prices'
        self.panel = Panel(prices.shift().fillna(1), prices, prices, prices, prices,
                           prices.A, prices.A, prices.A)
        self.baselines, self._reference = {}, (prices > prices.shift()).astype(float)

    monkeypatch.setattr(study, 'snapshot', lambda *_: 'prices')
    monkeypatch.setattr(V2Engine, '__init__', init)
    received = []

    def model(role, context):
        received.append((role, context))
        if role == 'engineer':
            return '{"hypothesis":"新方案","formula":"where(close>mean(close,10),1,0)"}'
        return '当前结果和下一步'

    monkeypatch.setattr(driver, 'propose', lambda log, name: propose(log, name, model))
    monkeypatch.setattr(driver, 'ask', model)
    config = tmp_path/'plan.json'
    config.write_text(json.dumps(dict(ticket=dict(id='new', title='测试', track='timing', objective='趋势',
                                                   budget=2, evaluation='v2'),
                                      proposals=[dict(formula='where(close>mean(close,5),1,0)', hypothesis='旧方案')])))
    args = Namespace(plan=config, action='run', id=None, root=tmp_path, history=None, rounds=1)
    driver.run(args)
    args.plan, args.id, args.action = None, 'new', 'auto'
    driver.run(args)
    assert [x[0] for x in received] == ['lead', 'market', 'timing', 'engineer', 'analyst']
    assert all('旧方案' in context and 'trend_net_20' in context for _, context in received)
    assert '新方案' in received[-1][1]
    state = target.raw('new')
    assert len(state['rounds']) == 2 and state['memory'][-1] == '当前结果和下一步'
    assert all('v2' in row for row in state['rounds'])
    args.plan = config
    config.write_text(config.read_text().replace('"evaluation": "v2"', '"slot": "model"'))
    with pytest.raises(ValueError, match='不可改写'):
        driver.run(args)


def test_desktop_exchange_is_tagged_and_stops_on_closed_stream(tmp_path, monkeypatch, capsys):
    import io
    from tools.run_research_study import desktop_reply

    log = setup_study(tmp_path)
    monkeypatch.setattr('sys.stdin', io.StringIO('方向\n市场\n趋势\n{"hypothesis":"回补","formula":"0.5"}\n'))
    result = propose(log, 'new', desktop_reply, driver='codex-desktop')
    assert 'codex-desktop' in result.summaries['engineer']
    requests = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [r['role'] for r in requests] == ['lead', 'market', 'timing', 'engineer']
    assert 'V2' in requests[0]['context'] and '市场' in requests[-1]['context']
    with pytest.raises(RuntimeError):
        desktop_reply('analyst', '反馈')
    assert log.read('new')['used'] == 0


def test_execution_fix_keeps_unaffected_model_and_separates_new_rules():
    state = dict(track='timing', slot='model', max_drawdown=.3, min_improvement=.002)
    # 这两个身份来自修复前的冻结模型，不能因修复旁路回放而失效。
    assert protocol_for(state) == 'c764be5474fde7967aa90b1d57bd164d13cb408f44901b209941e15d167fae9f'
    v2 = dict(state, evaluation='v2')
    assert protocol_for(v2) == 'ebfb69ac9d3a87b64d27687379a262ef3684c7e7951d73d5242f3aaa800d0f7c'
    assert protocol_for(dict(state, track='portfolio')) != protocol_for(state)
    assert protocol_for(dict(state, slot='exit')) != protocol_for(state)
    assert protocol_for(dict(v2, slot='exit')) != protocol_for(v2)
    assert protocol_for(dict(v2, max_drawdown=.25)) != protocol_for(v2)


def test_model_compatibility_is_bound_to_source_and_limits(monkeypatch):
    from evoquant.lab import runner
    from evoquant.lab.evaluation_v2 import study

    state = dict(track='timing', slot='model', evaluation='v2',
                 max_drawdown=.2175034438914576, min_improvement=.002)
    expected = 'c78208d18915f2499b5cf1d9ea9865a4c7c1d80a0523c0e615b4626285970ad3'
    assert protocol_for(state) == expected
    assert protocol_for(dict(state, min_improvement=.003)) != expected
    with monkeypatch.context() as edit:
        edit.setattr(runner, 'digest', lambda p: 'changed')
        assert protocol_for(state) != expected
    monkeypatch.setattr(study, 'digest', lambda p: 'changed')
    assert protocol_for(state) != expected
