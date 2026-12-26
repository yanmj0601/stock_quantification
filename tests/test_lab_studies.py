"""研究权限、重启、冻结和盲评边界。"""
import json
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from evoquant.api import create_app
from evoquant.lab.control import Journal, Ticket, Proposal, next_action
from evoquant.lab.review import Review
from evoquant.lab.runner import qualify


@pytest.fixture
def log(tmp_path):
    return Journal(tmp_path)


def new(log, budget=2):
    return log.create(Ticket(id='alpha', track='timing', objective='回调时尽量持有', title='趋势',
                             budget=budget), 'snapshot')


def submit(log, name='close', approved=True):
    idea = Proposal(hypothesis='试验', formula=name)
    version = log.start('alpha', idea)
    from evoquant.lab.artifacts import archive
    sha = archive(log.folder('alpha') / version, dict(version=version, snapshot='snapshot'), None, None)
    log.finish('alpha', version, {'annual': .1}, {'annual': .08},
               [] if approved else ['没有改善'], '新增择时', sha)
    return version


def test_budget_and_recovery(log):
    new(log)
    v = log.start('alpha', Proposal(hypothesis='A', formula='close'))
    with pytest.raises(RuntimeError):
        log.start('alpha', Proposal(hypothesis='B', formula='open'))
    log.recover('alpha')
    assert log.read('alpha')['used'] == 1
    with pytest.raises(ValueError):
        log.start('alpha', Proposal(hypothesis='不同描述', formula='close'))
    submit(log, 'open', False)
    assert log.read('alpha')['status'] == 'no_candidate'
    assert log.read('alpha')['used'] == 2
    assert next_action(remaining=0, qualified=0, paused=False) == 'no_candidate'
    assert next_action(remaining=0, qualified=1, paused=True) == 'paused'


def test_controls_preserve_history_and_no_restart(log):
    new(log)
    submit(log)
    first = log.read('alpha')
    log.control('alpha', 'pause', '', 'admin')
    with pytest.raises(RuntimeError):
        log.start('alpha', Proposal(hypothesis='A', formula='volume'))
    log.control('alpha', 'guide', '只研究退出', 'admin')
    log.control('alpha', 'resume', '', 'admin')
    submit(log, 'open', False)
    locked = log.read('alpha')
    assert locked['selected'] == first['rounds'][0]['version']
    assert locked['events'][:len(first['events'])] == first['events']
    assert '只研究退出' in locked['context']
    with pytest.raises(RuntimeError):
        log.control('alpha', 'resume', '', 'admin')
    with pytest.raises(ValueError):
        log.read('../reviews')


def test_no_promotion_on_low_exposure_or_missing_history():
    m = dict(annual=.2, max_drawdown=.12, exposure=.01, median_return=.5, entries=60,
             exits=50, active_days=200, winning_folds=3, traded_symbols=1000, beat_hold=.55)
    assert qualify('timing', m, {**m, 'annual': .1}, True)
    assert qualify('portfolio', {**m, 'exposure': .8, 'excess': .1}, m, False)


def test_review_is_private_and_snapshot_bound(log):
    new(log, 1)
    version = submit(log)
    before = log.read('alpha')
    review = Review(log)
    with pytest.raises(RuntimeError):
        review.decide('alpha', 'approve', 'admin', '原因', version, 'snapshot')
    review.record('alpha', version, 'snapshot', True, '私密结论', '2020-01-01', '2020-06-30')
    with pytest.raises(RuntimeError):
        review.decide('alpha', 'approve', 'admin', '原因', version, 'wrong')
    assert review.decide('alpha', 'approve', 'admin', '原因', version, 'snapshot')['status'] == 'approved'
    assert log.read('alpha') == before
    assert '私密结论' not in json.dumps(before, ensure_ascii=False)
    with pytest.raises(RuntimeError):
        review.record('alpha', version, 'snapshot', True, '重复检验', '2020-05-01', '2020-09-01')


def test_study_api_access(log, monkeypatch):
    new(log)
    monkeypatch.setenv('EVOQUANT_LAB_ROOT', str(log.root))
    with patch('evoquant.services.auth.AuthService') as service:
        account = service.return_value
        account.current.return_value = {'username': 'u', 'role': 'user'}
        client = TestClient(create_app(store=object()), headers={'Authorization': 'Bearer test'})
        roles = client.get('/api/studies').json()['roles']
        assert len(roles) == 9 and roles[-1]['id'] == 'evaluator'
        assert client.get('/api/evaluation-audits').json() == {'runs': []}
        path = '/api/studies/alpha'
        assert client.get(path).status_code == 200
        assert client.get(path+'/review').status_code == 403
        assert client.post(path+'/controls', json={'action':'pause'}).status_code == 403
        account.current.return_value = {'username': 'u', 'role': 'admin'}
        assert client.post(path+'/controls', json={'action':'guide','note':'  '}).status_code == 422
        assert client.post(path+'/controls', json={'action':'pause'}).json()['status'] == 'paused'
        assert client.get('/api/studies/unknown').status_code == 404


def test_sample_registry_excludes_other_studies_and_future_dates(log):
    from evoquant.lab.review import check_window
    new(log)
    with log.edit('alpha') as s:
        s['training_end'] = '2024-09-01'
    with pytest.raises(ValueError):
        check_window(log, '2024-08-01', '2025-01-01')
    with pytest.raises(ValueError):
        check_window(log, '2099-01-01', '2099-12-31')
    check_window(log, '2024-09-02', '2025-01-01')


def test_training_context_and_results_roundtrip(log):
    import json
    from evoquant.lab.artifacts import archive, read_round
    from evoquant.lab.timing import diagnostics, simulate
    from test_lab_timing import panel
    new(log, 1)
    p = panel([10, 10, 10, 12, 14, None, 7, 9, 11, 11])
    v = log.start('alpha', Proposal(hypothesis='持有', formula='.5'))
    sim = simulate(p, p.close * 0 + .5, .0015)
    report = diagnostics(p, sim)
    path = log.folder('alpha') / v
    sha = archive(path, report, p, sim)
    log.finish('alpha', v, report['metrics'], {'annual': 0.}, [], '持有', sha)
    detail = read_round(log, 'alpha', v, 'ABC')
    assert detail['curve'][5]['close'] is None
    assert detail['fills'][0]['action'] == '建仓'
    assert json.loads(json.dumps(report)) == read_round(log, 'alpha', v)
    with pytest.raises(KeyError):
        read_round(log, 'alpha', v, '未知代码')
    (path / 'report.gz').write_bytes(b'changed')
    with pytest.raises(RuntimeError):
        read_round(log, 'alpha', v)


def test_publication_signals_never_fallback_to_outdated_or_missing_candles():
    from datetime import date
    with patch('evoquant.services.auth.AuthService') as auth, \
            patch('evoquant.routes.signals.latest_completed_session', return_value=date(2024, 2, 2)), \
            patch('evoquant.routes.signals.read_publication') as publication:
        auth.return_value.current.return_value = {'username': 'me', 'role': 'user'}
        c = TestClient(create_app(store=object()), headers={'Authorization':'Bearer x'})
        publication.return_value = None
        assert c.get('/api/timing/signals').json()['stale']
        data = dict(market='US', publication_id='demo', name='demo', as_of_date='2024-02-01',
                    history={'A': {'candles': [['2024-02-02']], 'points': []},
                             'B': {'candles': [['2024-02-01']], 'points': []}})
        publication.return_value = data
        assert c.get('/api/timing/signals').json()['items'] == []
        data['as_of_date'] = '2024-02-02'
        assert c.get('/api/timing/signals').json()['items'] == [{'symbol':'A','signal':'等待'}]


def test_review_approval_fails_if_evidence_was_changed(log):
    from evoquant.lab.artifacts import archive
    new(log, 1)
    v = log.start('alpha', Proposal(hypothesis='样例', formula='1'))
    folder = log.folder('alpha') / v
    checksum = archive(folder, {'curve': []}, None, None)
    log.finish('alpha', v, {'annual': .1}, {'annual': .05}, [], '测试', checksum)
    review = Review(log)
    review.record('alpha', v, 'snapshot', True, '核验完成', '2021-01-01', '2021-12-31')
    (folder / 'report.gz').write_bytes(b'invalid')
    with pytest.raises(RuntimeError):
        review.decide('alpha', 'approve', 'admin', '意见', v, 'snapshot')


def test_stock_archive_uses_deterministic_timestamp(tmp_path):
    import zipfile
    from evoquant.lab.artifacts import archive
    from evoquant.lab.timing import diagnostics, simulate
    from test_lab_timing import panel
    p = panel([10, 10, 20, 20, 10, 10])
    sim = simulate(p, p.close * 0 + .5, .0015)
    archive(tmp_path / 'a', diagnostics(p, sim), p, sim)
    with zipfile.ZipFile(tmp_path / 'a' / 'stocks.zip') as z:
        assert all(info.date_time == (1980, 1, 1, 0, 0, 0) for info in z.infolist())


def test_training_candles_only_match_the_archived_input(tmp_path, monkeypatch):
    from evoquant.lab import chart
    base = tmp_path / 'inputs'
    base.mkdir()
    for name in ('manifest.json', 'etf-benchmarks.csv', 'vix-research.csv'):
        (base / name).write_text('test')
    (base / 'us-repaired.csv').write_text(
        'symbol,session,open,high,low,close,volume\n'
        'ABC,2026-01-02,8,11,7,9,20\n'
        'ABC,2026-01-05,9,12,8,10,0\n'
        'ABC,2026-01-06,11,12,8,10,12\n'
        'ABCD,2026-01-06,30,30,30,30,100\n')
    monkeypatch.setattr(chart, 'snapshot', lambda root: 'frozen')
    curve = [dict(session='2026-01-02', close=9), dict(session='2026-01-05', close=None),
             dict(session='2026-01-06', close=10)]
    candles = chart.training_candles(tmp_path, 'frozen', 'ABC', curve)
    assert candles == [['2026-01-02', 8, 11, 7, 9], ['2026-01-06', 11, 12, 8, 10]]
    assert not chart.training_candles(tmp_path, 'other', 'ABC', curve)
    curve[0]['close'] = 10
    assert not chart.training_candles(tmp_path, 'frozen', 'ABC', curve)
    assert not chart.training_candles(tmp_path / 'missing', 'frozen', 'ABC', curve)
