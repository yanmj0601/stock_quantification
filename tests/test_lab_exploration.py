"""三组工作台的分派、归因与防串组边界。"""
from collections import Counter
import json

import pytest

from evoquant.lab.control import Journal, Proposal
from evoquant.lab.exploration.policy import schedule, population, attribute, encode, overlap
from evoquant.lab.exploration.study import GuardedJournal, request, validate


def node(i=0, **changes):
    return dict(dict(n=i, version=f'v{i}', formula=f'where(close>mean(close,{i+1}),1,0)',
                     hypothesis='只读训练', qualified=True, score=55., risk=52., reasons=[],
                     path=f'p{i}', behavior=f'b{i}', cell=f'c{i}', credit=.1, mode='起点',
                     metrics=dict(annual=.08, upside_capture=.65, median_dd=.53,
                                  max_drawdown=.21, turnover=40., net_20=.6)), **changes)


def test_fixed_and_adaptive_dispatch_do_not_use_global_history():
    for group in 'ABC':
        nodes = [node()]
        for i in range(1, 11):
            step = schedule(group, nodes)
            assert all(0 <= k < i for k in step['parents'])
            assert len(step['parents']) == (2 if step['mode'] == '融合' else 1)
            nodes.append(node(i, mode=step['mode'], credit=float(step['mode'] == '创新')))
        count = Counter(x['mode'] for x in nodes[1:])
        if group == 'A':
            assert count == {'串行': 10}
        if group == 'B':
            assert count == {'深化': 4, '创新': 3, '融合': 2, '消融': 1}
        if group == 'C':
            assert len(count) == 4 and count['创新'] > count['深化']


def test_population_and_credit_never_override_v2_and_distinguish_sizing():
    base = node()
    blocked = node(1, qualified=False, score=99., cell='c0')
    assert population([base, blocked]) == [0]
    daily = [dict(session='d1', action='建仓'), dict(session='d2', action='清仓')]
    a = encode([daily], ['d1', 'd2'])
    b = encode([[dict(x, weight=.3) for x in daily]], ['d1', 'd2'])
    c = encode([daily[:1]], ['d1', 'd2'])
    assert overlap(a, b) == 1 and overlap(a, c) == .5
    step = schedule('B', [base])
    x = attribute(node(1), [base], step, [a], b)
    assert x['nearest'] == 0 and x['similarity'] == 1 and not x['improved']
    duplicate = attribute(node(1, path='p0'), [base], step, [a], b)
    assert not duplicate['credit']
    assert not attribute(blocked, [base], step, [a], c)['improved']
    assert attribute(node(1, metrics=dict(base['metrics'], upside_capture=.67)),
                     [base], step, [a], c)['improved']


def test_prompt_is_scoped_only_to_own_training_and_valid_formula():
    s = dict(objective='跨股', context=json.dumps(dict(guidance=['采用因果指标'])),
             private='审阅不得传递', evaluation='v2', max_drawdown=.22)
    prompt, context = request(s, [node()], schedule('B', [node()]))
    assert '采用因果指标' in context and '审阅不得传递' not in context and 'v3' not in context.lower()
    assert '单股择时' in prompt
    with pytest.raises(ValueError):
        validate(dict(formula='where(close>mean(close, 1), 1, 0)', hypothesis='重复'), [node()])
    with pytest.raises(ValueError):
        validate(dict(formula='close', hypothesis='越权', summaries=dict(lead='x')), [node()])


def test_guidance_revision_rejects_stale_proposal_before_budget(tmp_path):
    from evoquant.lab.evaluation_v2.study import V2Ticket
    j = Journal(tmp_path)
    name = 'test'
    original = j.create(V2Ticket(id=name, title=name, objective='通用', budget=10,
                                 track='timing', evaluation='v2'), 's')
    guarded = GuardedJournal(tmp_path, original['updated_at'], dict(mode='创新', parents=[0]))
    j.control(name, 'guide', '暂停该方向', '用户')
    with pytest.raises(RuntimeError):
        guarded.start(name, Proposal(formula='close', hypothesis='x'))
    assert j.raw(name)['used'] == 0


def test_prompt_retry_rejects_duplicate_without_spending_backtest(tmp_path):
    from evoquant.lab.exploration.driver import propose
    from evoquant.lab.evaluation_v2.study import V2Ticket
    log = Journal(tmp_path)
    log.create(V2Ticket(id='t', title='t', objective='提高捕获', budget=10, track='timing',
                        evaluation='v2'), 's')
    with log.edit('t') as s:
        s['exploration'] = dict(seed=node(), group='B', nodes=[], calls=[], dispatch={})
    replies = iter([node()['formula'], 'where(close>open,1,0)'])
    p, guarded = propose(log, 't', lambda prompt, context: json.dumps(
        dict(formula=next(replies), hypothesis='假设')), lambda _: None)
    assert log.raw('t')['used'] == 0 and len(log.raw('t')['exploration']['calls']) == 2
    version = guarded.start('t', p)
    assert log.raw('t')['exploration']['dispatch'][version]['parents'] == [0]


def test_group_summary_separates_v2_lock_from_special_goal_and_diversity():
    from evoquant.lab.exploration_summary import group_summary
    assert group_summary(dict(id='other')) is None
    one = node(1, similarity=.99, improved=True, parents=[0], mode='深化')
    two = node(2, similarity=1., improved=False, parents=[1], mode='消融',
               qualified=False, behavior=one['behavior'], score=98.)
    record = dict(id='lab-a', status='locked', selected=one['version'], used=2, budget=2,
                  exploration=dict(group='A', experiment='sample', seed=node(), nodes=[one, two],
                                   calls=[dict(seconds=1.2)]*3))
    result = group_summary(record)
    assert result['winner']['n'] == 1 and result['passed'] == result['improved'] == 1
    assert result['calls'] == 3 and result['new_behaviors'] == 1 and result['near'] == 2
    assert result['first_gain'] == 1 and 'formula' not in str(result)
    record.update(status='no_candidate', selected=None)
    assert group_summary(record)['winner'] is None


def test_normal_cli_cannot_inject_candidates_into_experiment(tmp_path, monkeypatch):
    from argparse import Namespace
    from evoquant.lab.evaluation_v2.study import V2Ticket
    from tools.run_research_study import run
    log = Journal(tmp_path)
    monkeypatch.setenv('EVOQUANT_LAB_ROOT', str(tmp_path))
    log.create(V2Ticket(id='t', title='t', objective='提高捕获', budget=10, track='timing',
                        evaluation='v2'), 's')
    with log.edit('t') as s:
        s['exploration'] = dict(group='A')
    with pytest.raises(RuntimeError, match='L3'):
        run(Namespace(action='auto', id='t', plan=None))
    assert log.raw('t')['used'] == 0


def test_v2_account_path_and_training_only_dispatch_do_not_cross_studies(tmp_path, monkeypatch):
    from evoquant.lab.evaluation_v2.study import V2Ticket
    from evoquant.lab.exploration.driver import propose
    from evoquant.lab.exploration_summary import catalog
    log = Journal(tmp_path)
    for group in 'ABC':
        log.create(V2Ticket(id=group, title=group, objective='目标'+group, budget=10,
                            track='timing',evaluation='v2'), 's')
        with log.edit(group) as s:
            s['exploration'] = dict(experiment='x', seed=node(), group=group, nodes=[],
                                    calls=[], dispatch={})
    def model(prompt, context):
        assert '目标C' in context and '目标A' not in context and '目标B' not in context
        log.control('C', 'pause', '', '测试')
        return json.dumps(dict(hypothesis='暂停后不能执行',formula='open>close'))

    with pytest.raises(RuntimeError, match='停止旧方向'):
        propose(log, 'C', model, lambda _: None)
    assert log.raw('C')['used'] == 0
    result = catalog(log)
    assert len(result['explorations']) == 3
    assert [r['calls'] for r in result['explorations'] if r['group'] == 'C'] == [1]


def test_exact_similarity_counts_stock_day_and_direction():
    dates = ['d1', 'd2']
    action = [dict(session='d1', action='建仓')]
    a = encode([action, []], dates)
    for b in [encode([[], action], dates), encode([[dict(session='d2', action='建仓')], []], dates),
              encode([[dict(session='d1', action='清仓')], []], dates)]:
        assert overlap(a, b) == 0
