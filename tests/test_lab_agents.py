"""离线驱动契约。不需要安装 Codex 或授予模型网络权限。"""
from unittest.mock import patch
import json

import pytest

from evoquant.lab.agents import ask, propose
from evoquant.lab.control import Journal, Ticket


def test_automatic_round_uses_separate_roles(tmp_path):
    log = Journal(tmp_path)
    log.create(Ticket(track='timing', id='timing', title='持仓', objective='少卖飞', budget=2), 'frozen')
    seen = []

    def reply(role, context):
        seen.append(role)
        assert 'reviewer' not in context
        if role == 'engineer':
            return '{"hypothesis":"突破","formula":"where(close>mean(close,10),1,0)"}'
        return '摘要'

    result = propose(log, 'timing', reply)
    assert seen == ['lead', 'market', 'timing', 'engineer']
    assert any(e['role'] == 'market' and e['summary'] == '摘要' for e in log.raw('timing')['events'])
    assert result.formula.startswith('where')


def test_missing_model_fails_closed(monkeypatch):
    monkeypatch.setenv('EVOQUANT_CODEX_BIN', '/does-not-exist/codex')
    with pytest.raises(RuntimeError):
        ask('lead', '本地样例')
    with pytest.raises(ValueError):
        ask('reviewer', '不能用研究入口审阅')


def test_resume_skips_completed_proposals_without_spending_a_round(tmp_path):
    from tools.run_research_study import candidates
    from evoquant.lab.control import Proposal
    log = Journal(tmp_path)
    log.create(Ticket(track='timing', id='t', title='趋势', objective='控制回撤', budget=2), 'data')
    first = Proposal(formula='close', hypothesis='旧方案')
    second = Proposal(formula='open', hypothesis='新方案')
    v = log.start('t', first)
    log.finish('t', v, {'annual': .1}, {'annual': .08}, ['回撤高'], 'close')
    assert candidates(log.raw('t'), [first, second]) == [second]


def test_human_interrupt_does_not_consume_a_candidate(tmp_path):
    log = Journal(tmp_path)
    log.create(Ticket(track='portfolio', id='p', title='选股', objective='行业中性', budget=2), 'f')
    def interrupt(role, context):
        log.control('p', 'pause', '停止', 'admin')
        return '摘要'
    with pytest.raises(RuntimeError):
        propose(log, 'p', interrupt)
    assert log.raw('p')['used'] == 0
