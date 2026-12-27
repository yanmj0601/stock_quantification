"""核验历史资料时，只认有证据的覆盖，不根据末条行情自动结算。"""
import json

import pandas as pd
import pytest

from evoquant.warehouse.universe import load_history, read_snapshots
from test_warehouse_universe import FIRST, snapshot, write
from test_plan_training_repairs import DAYS, freeze
from tools.plan_training_repairs import build


def audit(root, *, history=None, events=None, **options):
    from evoquant.warehouse.history_gaps import audit_history

    queue = build(root, events=events)
    manifest = json.loads((root / 'inputs' / 'manifest.json').read_bytes())
    return audit_history(manifest, queue, history=history, events=events, **options)


def records(tmp_path, name, *items):
    path = tmp_path / name
    path.write_text(json.dumps(items))
    return path


@pytest.mark.parametrize('field', ['source', 'classification', 'security_id', 'index_membership', 'sector'])
def test_history_rejects_placeholder_metadata(tmp_path, field):
    row = snapshot()
    if field in row:
        row[field] = 'Unknown'
    else:
        row['members'] = [dict(FIRST, **{field: 'None'})]
    with pytest.raises(ValueError, match='缺少'):
        list(read_snapshots(write(tmp_path, row)))


def test_missing_history_remains_uncovered_and_keeps_actual_gaps(tmp_path):
    freeze(tmp_path)
    report = audit(tmp_path)
    assert report['audit_only']
    assert report['history']['gaps'] == [dict(start=DAYS[0], end=DAYS[-1], sessions=8, reason='no_snapshot')]
    assert report['prices']['internal_gap']['sessions'] == 1
    assert report['prices']['zero_volume']['sessions'] == 1
    assert report['terminals'][0]['event_review'] == 'no_record'
    assert 'HELDOUT' not in json.dumps(report)


def test_incomplete_history_does_not_backfill_or_fall_back(tmp_path):
    freeze(tmp_path)
    item = dict(FIRST, symbol='ABC')
    row = snapshot(effective_on=DAYS[0], known_on=DAYS[1], valid_through=DAYS[-1],
                   members=[item, dict(FIRST, security_id='out')])
    missing = dict(row, effective_on=DAYS[3], known_on=DAYS[3], valid_through=DAYS[3], members=[row['members'][1]])
    correction = dict(row, effective_on=DAYS[3], known_on=DAYS[5], valid_through=DAYS[6],
                      members=[dict(item, delisted_on=DAYS[6])])
    path = write(tmp_path, correction, missing, row)
    result = audit(tmp_path, history=path)['history']
    assert result['matched_sessions'] == 3
    assert result['matched_member_days'] == 3
    assert result['tradable_member_days'] == 2
    assert result['unmatched_member_days'] == 3
    assert result['gaps'] == [dict(start=DAYS[n], end=DAYS[n], sessions=1, reason=why)
                              for n, why in [(0, 'no_snapshot'), (3, 'no_training_match'),
                                             (4, 'no_snapshot'), (6, 'no_active_member'), (7, 'no_snapshot')]]
    with pytest.raises(ValueError, match='未覆盖'):
        load_history(path, pd.Index(DAYS), pd.Index(['ABC']))


def test_index_changes_are_independent_of_full_history(tmp_path):
    freeze(tmp_path)
    change = dict(symbol='ABC', index_membership='SP400', change='removed', effective_on=DAYS[4],
                  known_on=DAYS[3], source='https://example.org/announcement', sector='Energy')
    records_path = records(tmp_path, 'changes.json', change, dict(change, symbol='HELDOUT'),
                           dict(change, change='added', known_on=None, index_membership='SP500'))
    report = audit(tmp_path, index_changes=records_path)
    assert report['history']['matched_sessions'] == 0
    assert report['index_changes']['in_window'] == 1
    assert report['index_changes']['outside_training'] == 1
    assert 'HELDOUT' not in json.dumps(report)
    with pytest.raises(ValueError, match='重复'):
        audit(tmp_path, index_changes=records(tmp_path, 'double.json', change, change))


EVENT = dict(symbol='ABC', status='confirmed', kind='cash', last_quote_on=DAYS[5],
             effective_on=DAYS[6], known_on=DAYS[5], cash_per_share=150, source='https://example.org/event')
RECEIPT = dict(symbol='ABC', kind='cash', last_quote_on=DAYS[5], effective_on=DAYS[6],
               settled_on=DAYS[7], known_on=DAYS[7], cash_per_share=150, source='https://example.org/receipt')


@pytest.mark.parametrize('changes,expected', [
    (None, 'missing'), ({}, 'ready_for_review'), ({'known_on': '2025-01-02'}, 'outside_window'),
    ({'cash_per_share': 100}, 'terms_mismatch'), ({'last_quote_on': DAYS[4]}, 'event_mismatch'),
    ({'settled_on': DAYS[5]}, 'date_conflict')])
def test_payment_requires_separate_receipt_and_matching_dates(tmp_path, changes, expected):
    freeze(tmp_path)
    events = records(tmp_path, 'events.json', EVENT)
    receipts = records(tmp_path, 'receipts.json', dict(RECEIPT, **changes)) if changes is not None else None
    [tail] = audit(tmp_path, events=events, settlements=receipts)['terminals']
    assert tail['event_review'] == 'ready_for_review'
    assert tail['settlement_review'] == expected


def test_date_conflict_and_absent_stock_terms_are_not_settlements(tmp_path):
    freeze(tmp_path)
    events = records(tmp_path, 'events.json', dict(EVENT, kind='stock', exchange_ratio=1., cash_per_share=None))
    assert audit(tmp_path, events=events)['terminals'][0]['settlement_review'] == 'missing_terms'
    receipts = records(tmp_path, 'receipts.json', RECEIPT)
    bad = records(tmp_path, 'bad.json', dict(EVENT, effective_on=DAYS[2]))
    assert audit(tmp_path, events=bad, settlements=receipts)['terminals'][0]['settlement_review'] == 'event_blocked'
    with pytest.raises(ValueError, match='末日'):
        audit(tmp_path, events=events, settlements=records(tmp_path,'unrelated.json',dict(RECEIPT, symbol='XYZ')))


def test_history_cli_reproducible_and_refuses_overwrite(tmp_path, monkeypatch):
    from pathlib import Path
    import subprocess
    import sys

    freeze(tmp_path)
    entrypoint = Path(__file__).parents[1] / 'tools/plan_training_repairs.py'
    # NAS 测试镜像仅安装依赖，子进程须与当前 pytest 使用同一份源码。
    monkeypatch.setenv('PYTHONPATH', str(entrypoint.parents[1] / 'src'))
    output = tmp_path / 'audit.json'
    args = [sys.executable, str(entrypoint), '--window', str(tmp_path), '--output', str(output), '--audit-history']
    command = subprocess.run(args, capture_output=True, text=True)
    assert command.returncode == 0, command.stderr
    before = output.read_bytes()
    assert json.loads(before)['history']['matched_sessions'] == 0
    assert subprocess.run(args, capture_output=True).returncode == 0
    events = records(tmp_path, 'events.json', EVENT)
    assert subprocess.run([*args, '--events', str(events)], capture_output=True).returncode != 0
    assert before == output.read_bytes()


def test_event_and_manifest_must_match_repair_queue(tmp_path):
    from evoquant.warehouse.history_gaps import audit_history

    freeze(tmp_path)
    events = records(tmp_path, 'events.json', EVENT)
    queue = build(tmp_path, events=events)
    manifest = json.loads((tmp_path / 'inputs' / 'manifest.json').read_bytes())
    with pytest.raises(ValueError, match='队列'):
        audit_history(dict(manifest, market='CN'), queue, events=events)
    records(tmp_path, 'events.json', dict(EVENT, known_on=None))
    with pytest.raises(ValueError, match='队列'):
        audit_history(manifest, queue, events=events)


@pytest.mark.parametrize('label', ['observed', 'prior', 'sec_nport_etf_holdings'])
def test_observation_sources_cannot_be_relabelled_as_index_history(tmp_path, label):
    with pytest.raises(ValueError, match='观测'):
        list(read_snapshots(write(tmp_path, snapshot(source=label))))


def test_cash_and_stock_terms_must_match_the_event_type(tmp_path):
    freeze(tmp_path)
    mixed = dict(EVENT, kind='mixed', successor_symbol='XYZ', exchange_ratio=.75)
    payment = dict(RECEIPT, kind='mixed', successor_symbol='XYZ', exchange_ratio=.75)
    events = records(tmp_path, 'events.json', mixed)
    settled = records(tmp_path, 'receipts.json', payment)
    assert audit(tmp_path, events=events, settlements=settled)['settlement_counts'] == {'ready_for_review': 1}
    # 现金事件不能靠回填换股数量来达成对价匹配。
    bad_event = records(tmp_path, 'events.json', dict(mixed, kind='cash'))
    wrong = records(tmp_path, 'receipts.json', dict(payment, kind='cash'))
    assert audit(tmp_path, events=bad_event, settlements=wrong)['settlement_counts'] == {'terms_mismatch': 1}


def test_industry_changes_count_only_within_window_and_known(tmp_path):
    freeze(tmp_path)
    row = dict(symbol='ABC', index_membership='SP500', effective_on=DAYS[4], change='added',
               known_on=DAYS[5], sector='Energy', source='https://example.org/notice')
    path = records(tmp_path, 'changes.json', row, dict(row, effective_on=DAYS[6], known_on='2025-02-01'),
                   dict(row, index_membership='SP400', change='removed', sector=None))
    out = audit(tmp_path, index_changes=path)['index_changes']
    assert out['in_window'] == 2 and out['with_sector'] == 1
    assert out['rows'][0]['visible_on'] == DAYS[5]
    assert out['rows'][1]['visible_on'] is None


def test_later_quote_does_not_authorize_patching_or_settling(tmp_path):
    from evoquant.warehouse.history_gaps import audit_history

    original = freeze(tmp_path)
    frozen = original.read_bytes()
    manifest = json.loads((original.parent / 'manifest.json').read_bytes())
    observation = dict(symbol='ABC', session=DAYS[7], checked_on='2026-12-26',
                       issuer='Example', positive_volume=True, source='https://example.org/quote')
    checks = records(tmp_path, 'quotes.json', observation)
    for confirmed in (False, True):
        event = EVENT if confirmed else dict(symbol='ABC', status='unknown', kind='unknown', last_quote_on=DAYS[5])
        events = records(tmp_path, 'events.json', event)
        queue = build(tmp_path, events=events)
        queue['candidates'] = [dict(symbol='ABC', session=day, kind='early_end', source=source)
                               for source in ('a', 'b') for day in DAYS[6:]]
        result = audit_history(manifest, queue, events=events, quote_checks=checks)
        row, = result['terminals']
        assert row['backup_sessions'] == 2
        assert row['quote_check']['session'] == DAYS[7]
        assert row['follow_up'] == ('isolate_event' if confirmed else 'check_identity_and_adjustment')
        assert row['settlement_review'] != 'ready_for_review'
        assert result['history']['matched_sessions'] == 0
    assert original.read_bytes() == frozen


@pytest.mark.parametrize('patch', [{'session': DAYS[5]}, {'session': '2024-03-10'},
                                   {'symbol': 'HELDOUT'}, {'positive_volume': False},
                                   {'checked_on': DAYS[4]}])
def test_later_quote_must_reference_the_actual_training_gap(tmp_path, patch):
    freeze(tmp_path)
    row = dict(symbol='ABC', session=DAYS[7], checked_on='2026-12-26', issuer='Example',
               positive_volume=True, source='https://example.org/quote')
    with pytest.raises(ValueError):
        audit(tmp_path, quote_checks=records(tmp_path, 'quotes.json', dict(row, **patch)))


def test_terminal_backups_compare_only_shared_trading_days_and_matching_source(tmp_path):
    from evoquant.warehouse.history_gaps import audit_history

    source = freeze(tmp_path)
    original = source.read_bytes()
    manifest = json.loads((source.parent / 'manifest.json').read_bytes())
    row = dict(symbol='ABC', market='US', adjusted=True, suspended=False, volume=1,
               open=10, high=10, low=10, close=10, source='one')
    backup = tmp_path / 'backup'
    backup.mkdir()
    # 无量、停牌、来源不同的重叠日期，不能混入该来源的复权价与成交量对比。
    records(backup, 'ABC.json', dict(row, session=DAYS[7]), dict(row, session=DAYS[6]),
            dict(row, session=DAYS[5], close=8, low=8, volume=2),
            dict(row, session=DAYS[4], source='other'), dict(row, session=DAYS[2]),
            dict(row, session=DAYS[1]))
    regular = build(tmp_path, backups=[backup])
    checked = build(tmp_path, backups=[backup], compare_tail=True)
    assert checked['candidates'] == regular['candidates']
    assert 'backup_checks' not in regular
    report = audit_history(manifest, checked)
    terminal, = report['terminals']
    check, = terminal['backup_checks']
    assert check['source'] == 'one' and check['candidate_sessions'] == 2
    assert check['common_sessions'] == 2
    assert check['first'] == DAYS[1] and check['last'] == DAYS[5]
    assert (check['min_close_ratio'], check['max_close_ratio']) == (1., 1.25)
    assert check['equal_volume_sessions'] == 1
    assert check['file_sha256'] == regular['candidates'][0]['file_sha256']
    assert source.read_bytes() == original


def test_terminal_backup_without_shared_price_is_explicit(tmp_path):
    freeze(tmp_path)
    backup = tmp_path / 'backup'
    backup.mkdir()
    records(backup, 'ABC.json', dict(symbol='ABC', market='US', adjusted=True, suspended=False, volume=1,
                                     session=DAYS[6], open=10, high=10, low=10, close=10, source='one'))
    queue = build(tmp_path, backups=[backup], compare_tail=True)
    check, = queue['backup_checks']
    assert check['common_sessions'] == 0
    assert check['min_close_ratio'] is None and check['max_close_ratio'] is None
    assert check['first'] is None and check['last'] is None
