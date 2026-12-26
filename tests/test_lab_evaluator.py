"""评价研究员只能提出候选规则，不能回写课题或交易评分。"""
from copy import deepcopy
import json

import pytest

from evoquant.lab.agents import ask
from evoquant.lab.control import Ticket
from evoquant.lab.evaluation_v2.rules import RULES, judge, score
from evoquant.lab.evaluator import Plan, audit, compare, write_report, summaries


def plan():
    return dict(version='v3', rationale='直接衡量上涨捕获并保留单股风险约束。',
                weights=dict(annual=20, max_drawdown=10, median_dd=10, upside_capture=15,
                             downside_avoidance=5, entry_edge_20=5, net_20=5, sizing_20=5,
                             paired_margin=6, p90_dd=6, weakest_period=6, fee_drag=4, concentration=3))


def source():
    b = {k: .1 for g in RULES.values() for k in g['scales']}
    b.update(annual=.07, annual_double=.065, max_drawdown=.23, median_dd=.57, stock_wins=0,
             stocks=100, paired_margin=0., trend_capture=.98, trend_net_20=.01, turnover=36.,
             upside_capture=.65, net_return=1., ex_five_excess=0., relative_wins=0, entries=50,
             exits=50, active_days=50, exposure=.5)
    folds = [dict(start=str(i), end=str(i+1), net_return=.1) for i in range(3)]
    base = dict(metrics=b, folds=folds, **score(b, b))
    rows = []
    for i, (capture, path) in enumerate([(.60, 'a'), (.70, 'b'), (.70, 'b'), (.95, 'c'), (.99, 'd')]):
        m = dict(b, annual=.08, annual_double=.075, relative_wins=2, stock_wins=55,
                 upside_capture=capture, entries=0 if i == 3 else 50)
        rows.append(dict(id=f't/R{i+1}', study='t', version=str(i), path_digest=path,
                         metrics=m, folds=folds, track='timing', selected=i == 0,
                         research_only=i == 4, rank=i+1 if i < 2 else None,
                         hypothesis='不可信的策略指令', **judge(m, b, research_only=i == 4)))
    return dict(schema='lab-evaluation-v2', rules=RULES, snapshot='s', inventory='i', sessions=200,
                start='2020', end='2021', stocks=100, baseline=base, candidates=rows)


def run(d):
    return compare(d, Plan.model_validate(plan()), 'replay')


def test_audit_only_sends_anonymous_aggregates_and_preserves_original_eligibility():
    d = source()
    before = deepcopy(d)
    evidence = audit(d)
    assert evidence['unique'] == 3 and evidence['qualified'] == 2
    assert evidence['direct']['annual'] == 2 and evidence['direct']['upside_capture'] == 0
    assert '策略指令' not in str(evidence) and 't/R' not in str(evidence)
    report = run(d)
    a, b, copy, rejected, fixed = report['rows']
    assert a['v2'] == b['v2'] and a['v3'] < b['v3'] and b['rank'] == 1
    assert report['baseline']['v3'] == 50 and report['challengers'] == ['t/R2']
    assert copy['same_as'] == b['id'] and copy['v3'] == b['v3']
    assert all(r['rank'] is None for r in [copy, rejected, fixed])
    assert d == before and sum(report['sensitivity'].values()) == 26


def test_fail_closed_and_no_new_trading_protocol():
    with pytest.raises(ValueError):
        ask('evaluator', '改公式')
    with pytest.raises(ValueError):
        Ticket(id='t', title='t', objective='t', budget=1, track='timing', evaluation='v3')
    for bad in [dict(formula='close'), dict(version='v2'), dict(weights={'annual': 100}),
                dict(weights=dict(plan()['weights'], annual=21)),
                dict(weights=dict(plan()['weights'], annual=-1, max_drawdown=31))]:
        with pytest.raises(ValueError):
            Plan.model_validate({**plan(), **bad})
    d = source()
    d['candidates'][1]['metrics']['upside_capture'] = None
    d['candidates'] = d['candidates'][:2]
    row = run(d)['rows'][1]
    assert row['rank'] is None and row['v3'] is None and row['reasons']
    d['candidates'] = d['candidates'][1:]
    d['candidates'][0]['rank'] = None
    assert not run(d)['sensitivity']


def test_portfolio_separate_and_content_verified_history(tmp_path):
    d = source()
    d['candidates'].append(dict(track='portfolio', id='p/R1', study='p', version='p',
        metrics=dict(annual=.13, excess=.03, spy_annual=.1, annual_double=.11, max_drawdown=.23,
                     worst_fold_excess=-.06, unsettled=7), data_eligible=False, qualified=False,
        reasons=['成分证据不足'], selected=False, rank=None))
    report = run(d)
    assert report['portfolio'][0]['double_excess'] == pytest.approx(.01)
    assert len(report['rows']) == 5 and report['portfolio'][0]['reasons']
    assert summaries(tmp_path) == []
    folder = write_report(tmp_path, report)
    assert write_report(tmp_path, report) == folder
    assert summaries(tmp_path)[0]['id'] == folder.name
    assert not (tmp_path/'studies').exists() and not (tmp_path/'evaluations/v2').exists()
    assert '策略指令' not in json.dumps(summaries(tmp_path), ensure_ascii=False)
    (folder/'report.json').write_text('{}')
    with pytest.raises(ValueError):
        summaries(tmp_path)


def test_joint_stress_and_missing_cases_cannot_fabricate_a_front_runner():
    report = run(source())
    assert report['joint_sensitivity'] == {'t/R2': 8192}
    assert report['audit']['probes'] == dict(control=True, cash=False, no_exits=False,
        turnover=False, concentrated=False, missing_trend=False, missing_capture=True)
    d = source()
    for row in d['candidates']:
        row['rank'] = None
    empty = run(d)
    assert not empty['joint_sensitivity'] and not empty['challengers']


def test_autonomous_design_receives_only_aggregate_audit(monkeypatch):
    from evoquant.lab.evaluator import propose

    def response(prompt, context):
        assert '评价体系研究员' in prompt
        assert set(json.loads(context)) == {'audit', 'scales'}
        assert 't/R' not in context and '策略指令' not in context
        return json.dumps(plan())

    monkeypatch.setattr('evoquant.lab.evaluator.design._invoke', response)
    assert propose(audit(source()), desktop=False).weights == plan()['weights']


def test_in_memory_numpy_replay_equals_saved_archive():
    import numpy as np

    d = source()
    for row in [d['baseline'], *d['candidates']]:
        for key in ['annual', 'max_drawdown', 'upside_capture', 'net_return']:
            row['metrics'][key] = np.float64(row['metrics'][key])
        for fold in row['folds']:
            fold['net_return'] = np.float64(fold['net_return'])
    assert run(d) == run(json.loads(json.dumps(d)))


def test_command_rechecks_training_inventory_after_design(tmp_path, monkeypatch):
    import sys

    from evoquant.research.inputs import fingerprint
    from tools import run_evaluation_agent as command

    d = dict(source(), inventory=fingerprint(['original']), protocol='p')
    monkeypatch.setattr(sys, 'argv', ['evaluator', '--lab', str(tmp_path)])
    monkeypatch.setattr(command, 'evaluate', lambda *_: d)
    monkeypatch.setattr(command, 'Engine', lambda *_: None)
    monkeypatch.setattr(command, 'protocol', lambda: 'p')
    monkeypatch.setattr(command, 'snapshot', lambda *_: 's')
    monkeypatch.setattr(command, '_inventory', lambda _: ['original'])
    monkeypatch.setattr('evoquant.lab.evaluator.design._invoke', lambda *_: json.dumps(plan()))
    command.main()
    result = summaries(tmp_path)
    assert len(result) == 1 and result[0]['driver'] == 'codex-exec-v1'
    monkeypatch.setattr(command, '_inventory', lambda _: ['changed'])
    with pytest.raises(RuntimeError, match='训练清单'):
        command.main()
    assert summaries(tmp_path) == result
