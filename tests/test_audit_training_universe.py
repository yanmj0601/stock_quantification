"""用不含逐股行情文件的冻结清单验证训练池事后审计。"""
import json

import pytest

from evoquant.lab.artifacts import archive
from evoquant.lab.data import reference_digest
from evoquant.lab.control import Journal, Proposal, Ticket
from evoquant.research.inputs import digest, fingerprint
from tools.audit_training_universe import audit


DAYS = ['2024-03-01', '2024-03-04', '2024-03-05', '2024-03-06']


@pytest.fixture
def sample(tmp_path):
    inputs = tmp_path / 'inputs'
    inputs.mkdir()
    prices = 'a' * 64
    vix = 'b' * 64
    meta = dict(market='US', session_dates=DAYS, data_sha256=prices, vix_sha256=vix,
                symbol_split=dict(train=['ABC', 'DEF', 'XYZ'], validation=['UNSEEN']),
                coverage={
                    'ABC': dict(first=DAYS[0], last=DAYS[1], sessions=2, missing_inside=0,
                                spans=[[DAYS[0], DAYS[1]]]),
                    'DEF': dict(first=DAYS[1], last=DAYS[-1], sessions=2, missing_inside=1,
                                spans=[[DAYS[1], DAYS[1]], [DAYS[-1], DAYS[-1]]]),
                    'XYZ': dict(first=DAYS[0], last=DAYS[-1], sessions=4, missing_inside=0,
                                spans=[[DAYS[0], DAYS[-1]]]),
                    'UNSEEN': None,
                })
    (inputs / 'manifest.json').write_text(json.dumps(meta))
    (inputs / 'etf-benchmarks.csv').write_text('benchmarks')
    snapshot = fingerprint([digest(inputs / 'manifest.json'), prices, vix,
                            digest(inputs / 'etf-benchmarks.csv'), reference_digest(meta), None])
    return Journal(tmp_path / 'lab'), snapshot


def study(log, snapshot, *, symbol='ABC', stressed=.05):
    log.create(Ticket(id='unit', track='portfolio', title='测试', objective='核对', budget=1), snapshot)
    v = log.start('unit', Proposal(hypothesis='对照', formula='close'))
    report = dict(snapshot=snapshot, version=v, sector_mode='fixed', config={'initial_cash': 1000.},
                  curve=[dict(session=DAYS[-1], equity=1250., cash=1050.)],
                  metrics=dict(unsettled=200., zero_recovery_return=stressed, net_return=.25),
                  holdings=[dict(symbol=symbol, shares=4, price=50., value=200., frozen=True),
                            dict(symbol='XYZ', shares=6, price=50., value=300., frozen=False)])
    sha = archive(log.folder('unit') / v, report, None, None)
    log.finish('unit', v, {'annual': .1}, {'annual': .1}, ['样例'], 'close', sha)


def test_training_only_and_missing_tail_is_not_delisting(tmp_path, sample):
    log, snapshot = sample
    study(log, snapshot)
    data = audit(tmp_path, log)
    assert 'UNSEEN' not in json.dumps(data)
    assert data['history']['status'] == 'missing'
    assert data['coverage']['symbols'] == 3
    assert data['coverage']['complete'] == 1
    assert data['coverage']['late_start'] == 1
    assert data['coverage']['internal_missing_sessions'] == 1
    assert data['coverage']['tails'] == [
        dict(symbol='ABC', last=DAYS[1], missing_sessions=2)]
    row, = data['portfolios']
    assert row['unsettled'] == 200
    assert row['frozen_weight'] == pytest.approx(.16)
    assert row['zero_recovery_return'] == pytest.approx(.05)
    assert row['return_at_risk'] == pytest.approx(.20)
    assert row['frozen'][0]['missing_sessions'] == 2


def test_member_overlap_distinct_from_actual_quotes(tmp_path, sample):
    log, snapshot = sample
    study(log, snapshot)
    history = tmp_path / 'example.jsonl'
    members = [dict(symbol=s, security_id=s, sector='芯片', listed_on='2010-01-05',
                    index_membership='demo') for s in ['ABC', 'DEF', 'XYZ', 'OTHER']]
    item = dict(market='US', source='fixture', classification='test', effective_on=DAYS[0],
                known_on=DAYS[0], valid_through=DAYS[-1], members=members)
    history.write_text(json.dumps(item))
    result = audit(tmp_path, log, history=history)
    assert result['history']['min_member_coverage'] == .75
    assert result['history']['min_quoted_coverage'] == .25
    assert result['history']['worst_day'] == DAYS[2]
    assert result['portfolios'][0]['sector_mode'] == 'fixed'
    item['known_on'] = DAYS[1]
    history.write_text(json.dumps(item))
    with pytest.raises(ValueError, match=DAYS[0]):
        audit(tmp_path, log, history=history)


def test_rejects_inconsistent_report_or_foreign_study(tmp_path, sample):
    log, snapshot = sample
    study(log, snapshot, stressed=.25)
    with pytest.raises(ValueError, match='零回收'):
        audit(tmp_path, log)
    with log.edit('unit') as state:
        state['snapshot'] = 'foreign'
    with pytest.raises(ValueError, match='快照'):
        audit(tmp_path, log, studies=['unit'])


def test_rejects_symbol_outside_training(tmp_path, sample):
    log, snapshot = sample
    study(log, snapshot, symbol='UNSEEN')
    with pytest.raises(ValueError, match='训练'):
        audit(tmp_path, log)


def test_zero_volume_record_can_be_frozen_even_if_not_a_tail(tmp_path, sample):
    log, snapshot = sample
    study(log, snapshot, symbol='DEF')
    report = audit(tmp_path, log)['portfolios'][0]
    assert report['frozen'][0]['missing_sessions'] == 0
    assert report['frozen'][0]['last'] == DAYS[-1]


def test_incompatible_or_tampered_manifest_fails(tmp_path, sample):
    log, snapshot = sample
    study(log, snapshot)
    path = tmp_path / 'inputs' / 'manifest.json'
    meta = json.loads(path.read_bytes())
    meta['coverage']['ABC']['sessions'] += 1
    path.write_text(json.dumps(meta))
    with pytest.raises(ValueError, match='清单'):
        audit(tmp_path, log)


def cash_event(**changes):
    return dict(dict(market='US', currency='USD', symbol='ABC', issuer='Example',
                     last_quote_on=DAYS[1], effective_on=DAYS[3], known_on=DAYS[3],
                     cash_per_share=52., source='https://example.org/abc'), **changes)


@pytest.mark.parametrize('amount, delta', [(52., 8.), (49., -4.)])
def test_cash_scenario_only_replaces_frozen_value_and_preserves_audit(tmp_path, sample, amount, delta):
    log, snapshot = sample
    study(log, snapshot)
    baseline = audit(tmp_path, log)
    assert 'cash_scenario' not in baseline['portfolios'][0]
    path = tmp_path / 'cash.json'
    path.write_text(json.dumps([cash_event(cash_per_share=amount), cash_event(symbol='XYZ')]))
    result = audit(tmp_path, log, cash_scenario=path)
    row = result['portfolios'][0]
    scenario = row.pop('cash_scenario')
    assert row == baseline['portfolios'][0]
    assert scenario['delta'] == delta
    assert scenario['equity'] == 1250 + delta
    assert scenario['net_return'] == pytest.approx(.25 + delta/1000)
    assert scenario['retained_value'] == 0
    item, = scenario['positions']
    assert item['status'] == 'matched'
    assert item['intervening_sessions'] == [DAYS[2]]
    assert item['assumed_cash'] == amount * 4
    assert item['source'] == 'https://example.org/abc'
    assert audit(tmp_path, log) == baseline


@pytest.mark.parametrize('changes, status', [
    ({'symbol': 'XYZ'}, 'missing'),
    ({'known_on': '2024-03-07'}, 'not_known'),
    ({'effective_on': '2024-03-07'}, 'not_effective'),
    ({'last_quote_on': DAYS[0]}, 'quote_mismatch'),
])
def test_cash_scenario_retains_unmatched_frozen_amount(tmp_path, sample, changes, status):
    log, snapshot = sample
    study(log, snapshot)
    path = tmp_path / 'cash.json'
    path.write_text(json.dumps([cash_event(**changes)]))
    scenario = audit(tmp_path, log, cash_scenario=path)['portfolios'][0]['cash_scenario']
    assert scenario['delta'] == 0
    assert scenario['retained_value'] == 200
    assert scenario['equity'] == 1250
    assert scenario['positions'][0]['status'] == status


@pytest.mark.parametrize('events', [
    [cash_event(), cash_event()],
    [cash_event(cash_per_share=0)],
    [cash_event(cash_per_share=float('inf'))],
    [cash_event(currency='HKD')],
    [cash_event(effective_on=DAYS[1])],
])
def test_ambiguous_or_invalid_cash_event_fails(tmp_path, sample, events):
    log, snapshot = sample
    study(log, snapshot)
    path = tmp_path / 'cash.json'
    path.write_text(json.dumps(events))
    with pytest.raises(ValueError):
        audit(tmp_path, log, cash_scenario=path)
