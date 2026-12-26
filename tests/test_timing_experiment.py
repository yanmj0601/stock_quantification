from datetime import date, timedelta

import pytest

from evoquant.services.timing_experiment import DailyBar, replay_block, split_symbols


def test_short_signal_executes_next_open_and_pays_weekend_borrow():
    days = [date(2025, 1, day) for day in (2, 3, 6)]
    bars = {'SOXX': {day: DailyBar(day, 100 if i < 2 else 90, 101, 89,
                                 100 if i < 2 else 90, 1000)
                     for i, day in enumerate(days)}}
    def decide(context):
        assert context.history['SOXX'][-1].session == context.session
        return {'SOXX': -0.4} if context.session == days[0] else {}
    result = replay_block(days, bars, decide, fee_rate=0)['symbols']['SOXX']
    borrow_fee = 40_000 * 0.08 * 3 / 365
    assert result['borrow_fee'] == pytest.approx(borrow_fee)
    assert result['ending_cash'] == pytest.approx(104_000 - borrow_fee)
    assert [(p['side'], p['session'], p['forced']) for p in result['points']] == [
        ('sell', '2025-01-03', False), ('buy', '2025-01-06', True),
    ]


def test_split_holds_out_entire_symbols():
    symbols = [f'S{index}' for index in range(100)]
    split = split_symbols(symbols, 42)
    assert split == split_symbols(list(reversed(symbols)), 42)
    assert len(split['validation']) == 5
    assert not set(split['train']) & set(split['validation'])
    assert set(split['train'] + split['validation']) == set(symbols)


def test_publish_history_without_separate_candidate_scan(tmp_path, monkeypatch):
    from unittest.mock import patch

    from fastapi.testclient import TestClient
    from evoquant.api import create_app
    from evoquant.research.inputs import save
    from evoquant.research.release import snapshot as publish
    from evoquant.research.robot import Rules

    snapshot = tmp_path / 'published.json'
    days = [date(2025, 1, 1) + timedelta(days=i) for i in range(60)]
    bars = {'SOXX': {d: DailyBar(d, 100, 101, 99, 100, 1000) for d in days}}
    bars['SOXX'][days[-1]] = DailyBar(days[-1], 101, 107, 101, 107, 2000)
    vix = dict.fromkeys([days[0]-timedelta(days=1), *days], 15.)
    spec = dict(symbol_split={'train': ['SOXX']}, fee_rate=.001, initial_cash=100000)
    published = publish(days, bars, vix, spec, Rules(), '测试发布策略')
    assert 'candidates' not in published
    save(snapshot, published)
    monkeypatch.setenv('EVOQUANT_TIMING_PUBLICATION', str(snapshot))
    with patch('evoquant.services.auth.AuthService') as auth:
        auth.return_value.current.return_value = {'username': 'admin', 'role': 'admin'}
        client = TestClient(create_app(store=object()), headers={'Authorization': 'Bearer example'})
        assert client.get('/api/timing/candidates').status_code == 404
        chart = client.get('/api/timing/history/US/SOXX', params={'publication_id': published['publication_id']}).json()
        assert chart['rule_version'] == published['version']
        assert chart['points'][-1]['session'] == published['as_of_date']
        assert chart['points'][-1]['kind'] == 'trigger'
        assert client.get('/api/timing/history/US/SOXX', params={'publication_id': 'old'}).status_code == 409
        default_chart = client.get('/api/timing/history/US/SOXX')
        assert default_chart.status_code == 200
        assert default_chart.json()['strategy_name'] == '测试发布策略'
        assert default_chart.json()['points'] == chart['points']
        assert 'experiment_id' not in default_chart.json() and 'experiment_id' not in published
        assert default_chart.json()['publication_id'] == published['publication_id']

        replacement = publish(days, bars, vix, spec, Rules(), '新默认机器人')
        save(snapshot, replacement, replace=True)
        assert client.get('/api/timing/history/US/SOXX', params={'publication_id': published['publication_id']}).status_code == 409
        switched = client.get('/api/timing/history/US/SOXX').json()
        assert 'experiment_id' not in switched
        assert switched['publication_id'] == replacement['publication_id']



def test_position_survives_old_block_boundary_and_missing_day():
    days = [date(2025, 1, 1) + timedelta(days=i) for i in range(70)]
    bars = {'SOXX': {
        day: DailyBar(day, 100, 100 + i, 100, 100 + i, 1000)
        for i, day in enumerate(days) if i != 40
    }}

    def decide(context):
        return {'SOXX': 1} if context.session == days[35] else {}

    result = replay_block(days, bars, decide, fee_rate=0)['symbols']['SOXX']
    assert result['missing_sessions'] == 1
    assert result['ending_quantity'] == 0
    assert [(p['session'], p['forced']) for p in result['points']] == [
        (days[36].isoformat(), False), (days[-1].isoformat(), True),
    ]
    assert result['net_return'] == pytest.approx(.69)


@pytest.mark.parametrize('weight', [1, -1])
def test_terminal_gap_reports_unsettled_without_backdating(weight):
    days = [date(2025, 1, day) for day in range(1, 6)]
    bars = {'AAA': {
        day: DailyBar(day, 100, 105, 95, 100 + index, 1000)
        for index, day in enumerate(days[:3])
    }}

    def decide(context):
        return {'AAA': weight} if context.session == days[0] else {}

    result = replay_block(days, bars, decide)['symbols']['AAA']
    assert result['ending_quantity'] * weight > 0
    assert not any(p['forced'] for p in result['points'])
    assert result['equity'][-1] == pytest.approx(result['ending_cash'] + result['ending_quantity']*102)


def test_signal_diagnostics_only_measure_returns_and_adverse_moves():
    from evoquant.services.timing_diagnostics import signal_diagnostics

    days = [date(2025, 1, 1) + timedelta(days=i) for i in range(20)]
    bars = {'AAA': {day: DailyBar(day, 100, 100, 100, 100, 1000) for day in days}}
    for index in (16, 18):
        bars['AAA'][days[index]] = DailyBar(days[index], 100, 110, 100, 110, 1000)
    block = {'session_dates': [day.isoformat() for day in days], 'symbols': {'AAA': {'points': [
        {'session': days[14].isoformat(), 'target_weight': .5, 'price': 100, 'forced': False},
        {'session': days[16].isoformat(), 'target_weight': 0, 'price': 100, 'forced': False},
    ]}}}
    results = {(row['action'], row['horizon']): row for row in signal_diagnostics(block, bars, 0, 0)}
    assert results['entry', 3]['mean_net'] == pytest.approx(.10)
    assert results['exit', 3]['mean_net'] == pytest.approx(-.10)
    assert results['exit', 3]['mean_adverse'] == pytest.approx(.10)
    assert all('mean_reward' not in row for row in results.values())
    assert ('exit', 5) not in results


def test_publish_requires_the_reviewed_complete_current_preview(tmp_path):
    from evoquant.research.inputs import fingerprint, save
    from evoquant.research.release import promote_preview

    preview = tmp_path / 'preview.json'
    publication = tmp_path / 'published.json'
    save(publication, {'version': 'previous'})
    day = '2026-12-18'
    snapshot = dict(version='v5', market='US', robot_default=True, as_of_date=day,
                    history={'AAPL': {'candles': [[day, 10, 11, 9, 10]]}})
    snapshot['publication_id'] = fingerprint(snapshot)
    save(preview, snapshot)
    args = dict(version='v5', session=day, symbols={'AAPL'})
    for extra in (
        {'preview_id': 'different'},
        {'session': '2026-12-21'},
        {'symbols': {'AAPL', 'SOXX'}},
        {'version': 'other'},
    ):
        with pytest.raises(ValueError):
            promote_preview(preview, publication, **(dict(args, preview_id=snapshot['publication_id']) | extra))
        assert publication.read_text() == '{"version": "previous"}'
    promote_preview(preview, publication, **args, preview_id=snapshot['publication_id'])
    assert publication.read_bytes() == preview.read_bytes()
