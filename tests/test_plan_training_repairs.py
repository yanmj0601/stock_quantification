"""修复队列只在冻结窗口做离线诊断，不为缺失日生成交易或改写原行情。"""
import gzip
import json

import pytest

from evoquant.warehouse.inputs import digest, fingerprint
from tools.plan_training_repairs import build, write_queue


DAYS = [f'2024-03-{day:02d}' for day in [1, 4, 5, 6, 7, 8, 11, 12]]


def freeze(root, rows=None):
    base = root / 'inputs'
    base.mkdir(exist_ok=True)
    path = base / 'us-repaired.csv'
    if rows is None:
        rows = [f'ABC,{DAYS[1]},10,10,10,10,1', f'ABC,{DAYS[2]},10,10,10,10,0',
                f'ABC,{DAYS[4]},80,80,10,10,1', f'ABC,{DAYS[5]},9,10,9,10,1',
                'HELDOUT,forbidden,not,a,price,bar,?']
    path.write_text('symbol,session,open,high,low,close,volume\n' + '\n'.join(rows) + '\n')
    (base / 'vix-research.csv').write_text('x')
    data = dict(market='US', session_dates=DAYS, symbol_split={'train': ['ABC'], 'validation': ['HELDOUT']},
                coverage={'ABC': dict(first=DAYS[1], last=DAYS[5], sessions=4, missing_inside=1,
                                      spans=[[DAYS[1], DAYS[2]], [DAYS[4], DAYS[5]]])},
                data_sha256=digest(path), vix_sha256=digest(base / 'vix-research.csv'))
    (base / 'manifest.json').write_text(json.dumps(data))
    return path


def test_training_only_splits_missing_and_zero_and_flags_reopened_jump(tmp_path):
    freeze(tmp_path)
    report = build(tmp_path)
    assert 'HELDOUT' not in json.dumps(report)
    rows = {r['kind']: r for r in report['queue']}
    assert len(rows) == len(report['queue']) == 6
    assert rows['late_start']['end'] == DAYS[0]
    assert rows['zero_volume']['start'] == DAYS[2]
    assert rows['internal_gap']['start'] == DAYS[3]
    assert rows['early_end']['sessions'] == 2
    assert rows['overnight']['ratio'] == 8 and rows['overnight']['start'] == DAYS[1]
    assert rows['overnight']['end'] == DAYS[4] and rows['overnight']['skipped_sessions'] == 2
    assert rows['intraday']['ratio'] == .125
    assert report['summary']['tradable'] == 3
    assert report['summary']['quoted'] == 4


def test_broken_snapshot_and_duplicate_and_bad_coverage_must_fail(tmp_path):
    path = freeze(tmp_path)
    path.write_text(path.read_text() + '\n')
    with pytest.raises(ValueError):
        build(tmp_path)
    freeze(tmp_path, [f'ABC,{DAYS[1]},10,10,10,10,1'] * 2)
    with pytest.raises(ValueError, match='重复'):
        build(tmp_path)
    freeze(tmp_path, [f'ABC,{DAYS[1]},10,10,10,10,1'])
    with pytest.raises(ValueError, match='覆盖'):
        build(tmp_path)
    freeze(tmp_path)
    manifest = tmp_path / 'inputs' / 'manifest.json'
    assert build(tmp_path)['manifest'] == fingerprint(json.loads(manifest.read_bytes()))
    (tmp_path / 'inputs' / 'vix-research.csv').write_text('changed')
    with pytest.raises(ValueError, match='摘要'):
        build(tmp_path)


def test_local_bars_only_supply_review_candidates_and_never_mutate(tmp_path):
    path = freeze(tmp_path)
    before = digest(path)
    folder = tmp_path / 'other'
    folder.mkdir()
    (folder / 'HELDOUT.json').write_text('forbidden')
    row = dict(symbol='ABC', session=DAYS[3], market='US', adjusted=True, suspended=False, volume=10,
               open=10, high=10, low=10, close=10, source='fixture')
    rows = [row, dict(row, session=DAYS[2], suspended=True), dict(row, session=DAYS[6], volume=0),
            dict(row, session='2025-03-04'), dict(row, session=DAYS[0], adjusted=False)]
    with gzip.open(folder / 'ABC.json.gz', 'wb') as file:
        file.write(json.dumps({'bars': rows}).encode())
    report = build(tmp_path, backups=[folder])
    assert report['summary']['candidate_sessions'] == 1
    [candidate] = report['candidates']
    assert candidate['symbol'] == 'ABC' and candidate['session'] == DAYS[3]
    assert candidate['kind'] == 'internal_gap' and candidate['source'] == 'fixture'
    assert candidate['file_sha256'] == digest(folder / 'ABC.json.gz')
    assert digest(path) == before and report['summary']['quoted'] == 4
    out = tmp_path / 'report.json'
    write_queue(out, report)
    write_queue(out, report)
    with pytest.raises(ValueError):
        write_queue(out, dict(report, changed=True))
    assert json.loads(out.read_bytes()) == report


@pytest.mark.parametrize('changes,expected', [
    ({}, 'ready_for_review'),
    ({'known_on': '2024-04-01'}, 'outside_window'),
    ({'effective_on': '2024-04-01'}, 'outside_window'),
    ({'status': 'unknown', 'known_on': None}, 'unverified'),
    ({'source': None}, 'unverified'),
    ({'last_quote_on': DAYS[1]}, 'last_quote_mismatch'),
])
def test_historical_evidence_never_settles_the_trade(tmp_path, changes, expected):
    freeze(tmp_path)
    entry = dict(symbol='ABC', issuer='issuer', kind='stock', status='confirmed',
                 effective_on=DAYS[6], known_on=DAYS[7], last_quote_on=DAYS[5],
                 source='https://example.org/notice', note='公告', successor_symbol='DEF', exchange_ratio=.95)
    path = tmp_path / 'events.json'
    path.write_text(json.dumps([dict(entry, **changes)]))
    report = build(tmp_path, events=path)
    [item] = [e for e in report['queue'] if e['kind'] == 'early_end']
    assert item['evidence']['review'] == expected
    assert item['sessions'] == 2 and report['summary']['tradable'] == 3
    assert 'cash' not in report and 'DEF' not in {r['symbol'] for r in report['queue']}


def test_evidence_must_be_unique_and_training_only(tmp_path):
    freeze(tmp_path)
    path = tmp_path / 'events.json'
    for names in [('ABC', 'ABC'), ('HELDOUT',)]:
        path.write_text(json.dumps([dict(symbol=name, status='unknown', kind='unknown') for name in names]))
        with pytest.raises(ValueError):
            build(tmp_path, events=path)
