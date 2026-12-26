"""锁定策略仅用于模拟，固定版本、训练归档和独立账户均不能随日更漂移。"""
from datetime import date

import numpy as np
import pandas as pd
import pytest

from evoquant.lab import publication
from evoquant.lab.timing import simulate
from evoquant.services.robot_quality import robot_state
from test_lab_timing import panel


def test_locked_study_refuses_implicit_or_altered_candidates():
    from evoquant.lab.runner import protocol
    from evoquant.research.inputs import fingerprint
    candidate = dict(formula='close > 5', rebalance=10, max_positions=12, overlay=False)
    version = fingerprint(['snapshot', protocol(), 'timing', 'model', .18, candidate])[:20]
    row = dict(qualified=True, version=version, strategy=dict(candidate, version=version, hypothesis='示例'))
    state = dict(status='locked', selected=version, rounds=[row], slot='model', track='timing',
                 protocol=protocol(), hard_stop=.18, snapshot='snapshot')
    assert publication.locked_model(state, version).formula == 'close > 5'
    for patch in [dict(status='active'), dict(track='portfolio'), dict(selected='other'),
                  dict(protocol='other'), dict(hard_stop=.1), dict(rounds=[dict(row, qualified=False)])]:
        with pytest.raises(ValueError):
            publication.locked_model(dict(state, **patch), version)
    row['strategy']['formula'] = '0'
    with pytest.raises(ValueError):
        publication.locked_model(state, version)


def test_daily_replay_uses_fill_day_and_keeps_last_decision_open():
    p = panel([10, 10, 10, 10, 10])
    targets = pd.DataFrame({'ABC': [.35, 1., .35, 0., 1.]}, index=p.close.index)
    replay = simulate(p, targets, .0015)
    history = publication.history_for(p, replay)['ABC']
    points = history['points']
    assert [r['side'] for r in points] == ['buy', 'buy', 'sell', 'sell', 'buy']
    assert [r['session'] for r in points] == [*p.close.index[1:], p.close.index[-1]]
    assert points[0]['signalSession'] == p.close.index[0]
    assert [r['kind'] for r in points] == ['fill'] * 4 + ['trigger']
    assert robot_state(points, p.close.index[-1]) == '开多'
    p = panel([10, 10, None, 10, None])
    replay = simulate(p, pd.DataFrame({'ABC': [1., 0., np.nan, 0., np.nan]}, index=p.close.index), .0015)
    history = publication.history_for(p, replay)['ABC']
    assert len(history['points']) == 1
    assert [r[0] for r in history['candles']] == [p.close.index[j] for j in (0,1,3)]


def test_extend_frozen_panel_rescales_adjustments_and_never_fills_missing_quotes():
    p = panel([100., 100.])
    dates = ['2020-01-02', '2020-01-03', '2020-01-06']
    bars = [('ABC', dates[0], 50., 50., 50., 50., 1., 'src'),
            ('ABC', dates[-1], 51., 55., 50., 52., 1., 'src')]
    etfs = {s: dict(zip(dates, [25., 25., 26.])) for s in ('SPY', 'QQQ')}
    out = publication.extend(p, dates, bars, etfs)
    assert out.close['ABC'].iloc[[0,1,3]].tolist() == [100., 100., 104.]
    assert np.isnan(out.close['ABC'].iloc[2])
    assert out.spy.iloc[-1] == 104.
    assert not out.vix.iloc[2:].notna().any()
    with pytest.raises(ValueError):
        publication.extend(p, dates, bars, dict(etfs, QQQ={}))
    with pytest.raises(ValueError):
        publication.extend(p, dates, bars[:1], etfs)


def test_daily_refresh_follows_only_explicitly_pinned_study(tmp_path, monkeypatch):
    from evoquant.services import daily_timing
    from evoquant.research.inputs import save
    path = tmp_path / 'published.json'
    monkeypatch.setenv('EVOQUANT_TIMING_PUBLICATION', str(path))
    day = date(2026, 12, 24)
    assert not daily_timing.refresh(day)
    save(path, dict(version='old', as_of_date='2026-12-18', history={}))
    assert not daily_timing.refresh(day)
    base = dict(study_id='study', version='v1', publication_id='id', as_of_date=str(day),
                robot_default=True, market='US', history={}, mode='locked_simulation')
    save(path, base, replace=True)
    monkeypatch.setattr(daily_timing, 'quote_count', lambda day, symbols: 0)
    assert not daily_timing.refresh(day)
    monkeypatch.setattr(daily_timing, 'quote_count', lambda day, symbols: 1)
    monkeypatch.setattr(daily_timing, 'generate', lambda *args: dict(base, version='v2'))
    with pytest.raises(ValueError):
        daily_timing.refresh(day)
    assert daily_timing.read_publication()['version'] == 'v1'


def test_resume_after_frozen_window_gap_keeps_gaps_and_uses_last_common_quote():
    p = panel([100., None])
    dates = ['2020-01-02', '2020-01-03']
    etfs = {s: dict(zip(dates, [10., 11.])) for s in ('SPY', 'QQQ')}
    bars = [('ABC', '2020-01-01', 50., 50., 50., 50., 1., 'src'),
            ('ABC', '2020-01-03', 54., 54., 54., 54., 1., 'src')]
    out = publication.extend(p, dates, bars, etfs)
    assert np.isnan(out.close['ABC'].iloc[1])
    assert out.close['ABC'].iloc[2] == 108.


def test_refresh_publishes_new_day_once_and_does_not_replace_on_error(tmp_path, monkeypatch):
    from evoquant.services import daily_timing
    from evoquant.research.inputs import save
    from evoquant.services.timing_publication import daily_summary, publication_signal
    path = tmp_path / 'published.json'
    monkeypatch.setenv('EVOQUANT_TIMING_PUBLICATION', str(path))
    before = dict(study_id='s', version='fixed', publication_id='before', as_of_date='2026-12-22',
                  mode='locked_simulation', robot_default=True, market='US', training_end='2026-12-18',
                  history={'AAA': dict(candles=[['2026-12-22', 1, 2, 1, 1]], points=[])})
    save(path, before)
    calls = []
    day = date(2026, 12, 23)
    monkeypatch.setattr(daily_timing, 'quote_count', lambda day, symbols: 1)
    monkeypatch.setattr(daily_timing, 'latest_completed_session', lambda *args: day)
    monkeypatch.setattr(daily_timing, 'market_sessions', lambda market, start, now: [start, day])
    monkeypatch.setattr(daily_timing, '_quote_window', lambda *args, **kwargs: ('revision', []))

    def generate(study, version, target):
        calls.append((study, version, target))
        if target != day:
            raise ValueError('ETF 缺线')
        return dict(before, publication_id='after', as_of_date=str(target), quote_count=1,
                    quote_anchors={'AAA': before['training_end']}, quote_fingerprint='revision',
                    history={'AAA': dict(candles=[[str(target), 1, 2, 1, 1]], points=[
                        dict(session=str(day), kind='trigger', side='buy', target_weight=1)])})

    monkeypatch.setattr(daily_timing, 'generate', generate)
    assert daily_timing.refresh(day)
    assert not daily_timing.refresh(day)
    assert calls == [('s', 'fixed', day)]
    data = daily_timing.read_publication()
    assert data['publication_id'] == 'after' and publication_signal(data, 'AAA', str(day)) == '开多'
    assert daily_summary(data, str(day))[0]['version'] == 'fixed'
    with pytest.raises(ValueError, match='ETF'):
        daily_timing.refresh(date(2026, 12, 24))
    assert daily_timing.read_publication() == data
    assert daily_summary(data, '2026-12-24')[0]['stale']


def test_activate_rejects_wrong_preview_identity(tmp_path, monkeypatch):
    from evoquant.services import daily_timing
    from evoquant.research.inputs import save
    output = tmp_path / 'published.json'
    monkeypatch.setenv('EVOQUANT_TIMING_PUBLICATION', str(output))
    save(output, {'publication_id': 'last'})
    preview = tmp_path / 'preview.json'
    save(preview, {'publication_id': 'wrong'})
    with pytest.raises(ValueError, match='预览'):
        daily_timing.activate(preview, 's', 'v', 'wrong', date(2026, 12, 24))
    assert daily_timing.read_publication() == {'publication_id': 'last'}
