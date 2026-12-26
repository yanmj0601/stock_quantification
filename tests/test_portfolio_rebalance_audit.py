"""只允许合并封存的调仓训练组。所有归档均为临时合成行情生成。"""
import json
import shutil

import numpy as np
import pandas as pd
import pytest

from evoquant.lab.control import Journal
from evoquant.lab.data import Panel
from evoquant.lab.portfolio_rebalance.models import Plan
from evoquant.research.inputs import fingerprint
from tools import audit_portfolio_rebalance as audit


def test_global_summary_breaks_ties_in_order_and_excludes_failed_or_repeated_controls():
    def row(label, path, score, *, unique=True, passed=True):
        return dict(label=label, behavior=path, unique=unique, passed=passed, improved=passed,
                    challenge=False, scores=dict(balanced=score, growth=score, defensive=score))

    rows = [row('A-R1', 'control', 99, unique=False), row('A-R2', 'failed', 98, passed=False),
            row('B-R1', 'first', 70), row('C-R1', 'first', 70), row('C-R2', 'tie', 70)]
    summary = audit._summary(rows)
    assert set(summary['representatives'].values()) == {'B-R1'}
    assert summary['distinct'] == 4 and summary['unique'] == 3
    assert summary['unique_counts']['improved'] == 2
    assert set(audit._summary(rows[:2])['representatives'].values()) == {None}


@pytest.fixture(scope='module')
def sealed_archive(tmp_path_factory):
    from evoquant.lab.portfolio_rebalance.driver import Session, run

    source = tmp_path_factory.mktemp('controls')
    days = pd.bdate_range('2024-01-01', periods=100).strftime('%Y-%m-%d')
    prices = pd.DataFrame(100 + np.random.default_rng(7).normal(size=(100, 20)).cumsum(0),
                          index=days, columns=[str(i) for i in range(20)])
    panel = Panel(prices, prices+2, prices-2, prices, prices*100_000,
                  prices['0'], prices['1'], prices['2']/5)
    plan = Plan(id='schedule', objective='合成调仓对照', budget=1)
    log = Journal(source)
    session = Session(panel, 'fixture')
    for group, rule in [('A', dict(mode='staggered', batches=2)),
                        ('B', dict(mode='event', review=2, trend_days=20)),
                        ('C', dict(mode='hybrid', batches=2, review=2))]:
        def reply(*_, strategy=rule):
            return json.dumps(dict(hypothesis='对照', strategy=strategy))

        run(plan, log, session, group, 1, reply)
    return source, plan


@pytest.fixture
def saved(sealed_archive, tmp_path, monkeypatch):
    source, plan = sealed_archive
    shutil.copytree(source / 'studies', tmp_path / 'studies')
    monkeypatch.setattr(audit, 'snapshot', lambda root: 'fixture')
    return Journal(tmp_path), plan


def test_audit_reads_only_target_studies_and_writes_separate_immutable_json(saved):
    log, plan = saved
    unrelated = log.folder('unrelated')
    unrelated.mkdir()
    (unrelated / 'state.json').write_text('不可解析')
    before = {p: p.read_bytes() for p in log.root.glob('studies/**/*') if p.is_file()}
    out = audit.collect(log, plan)
    assert out['overall']['count'] == 3
    assert set(out['by_group']) == set('ABC')
    assert set(out['representatives']) == {'growth', 'balanced', 'defensive'}
    assert sum(g['improved'] for g in out['by_group'].values()) == out['overall']['improved']
    assert sum(g['challenge'] for g in out['by_group'].values()) == out['overall']['challenge']
    assert all(not row['data_eligible'] for row in out['rows'])
    for row in out['rows']:
        assert len(row['phases']) == 20
        for name, ref in out['controls'].items():
            paired = row['paired'][name]
            assert len(paired['deltas']) == 20
            assert paired['annual_wins'] == row['summary']['beat_' + name.lower()]
            assert paired['deltas'][2]['annual'] == pytest.approx(
                row['phases'][2]['metrics']['annual'] - ref['phases'][2]['metrics']['annual'])
    path = audit.write_report(log, out)
    assert path == (log.root / 'evaluations' / 'portfolio-rebalance' / fingerprint(out)[:20]
                    / '调仓复核.json')
    assert json.loads(path.read_bytes()) == out
    assert audit.write_report(log, out) == path
    assert before == {p: p.read_bytes() for p in log.root.glob('studies/**/*') if p.is_file()}
    path.write_text('{}')
    with pytest.raises(RuntimeError, match='不一致'):
        audit.write_report(log, out)
    assert path.read_text() == '{}'


@pytest.mark.parametrize('condition', ['active', 'qualified', 'selected', 'incomplete'])
def test_one_unsealed_group_blocks_all_reports(saved, monkeypatch, condition):
    log, plan = saved
    folder = log.folder('schedule-c')
    state = log.raw('schedule-c')
    if condition == 'qualified':
        state['rounds'][0]['qualified'] = True
    elif condition == 'active':
        state['status'] = 'active'
    elif condition == 'selected':
        state['selected'] = state['rounds'][0]['version']
    else:
        state['used'] = 0
    (folder / 'state.json').write_text(json.dumps(state))
    monkeypatch.setattr(audit, 'verified_report', lambda *_: pytest.fail('封存前不能读取归档'))
    with pytest.raises(ValueError):
        audit.collect(log, plan)
    assert not (log.root / 'evaluations').exists()


@pytest.mark.parametrize('condition', ['scores', 'controls', 'champions', 'version', 'snapshot',
                                       'behavior', 'protocol', 'artifact', 'style', 'attempt'])
def test_recheck_rejects_changed_evidence(saved, monkeypatch, condition):
    log, plan = saved
    state = log.raw('schedule-a')
    info, row = state['portfolio_rebalance'], state['rounds'][0]
    if condition == 'scores':
        row['node']['evaluation']['summary']['mean_annual'] += .01
    elif condition == 'controls':
        info['controls']['A5']['phases'][4]['annual_double'] += .01
    elif condition == 'champions':
        info['champions']['balanced'] = 888
    elif condition == 'behavior':
        row['node']['behavior'] = 'wrong'
    elif condition == 'style':
        row['node']['style'] = 'other'
    elif condition == 'attempt':
        state['attempts'][0] = 'wrong'
    elif condition == 'version':
        row['strategy']['retain'] = 12
    elif condition == 'snapshot':
        monkeypatch.setattr(audit, 'snapshot', lambda root: 'changed')
    elif condition == 'protocol':
        state['protocol'] = 'changed'
    else:
        (log.folder('schedule-a') / row['version'] / 'report.gz').write_bytes(b'!')
    (log.folder('schedule-a') / 'state.json').write_text(json.dumps(state))
    with pytest.raises((ValueError, RuntimeError)):
        audit.collect(log, plan)
    assert not (log.root / 'evaluations').exists()
