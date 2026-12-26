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


@pytest.fixture
def locked_v2(tmp_path, monkeypatch, request):
    """只用合成行情走 V2 真实的准入、锁定、归档和模拟流程。"""
    from types import SimpleNamespace

    from evoquant.lab.control import Journal, Proposal
    from evoquant.lab.data import Panel
    from evoquant.lab.evaluation_v2 import study
    from evoquant.services import daily_timing

    monkeypatch.setenv('EVOQUANT_LAB_ROOT', str(tmp_path / 'lab'))
    monkeypatch.setenv('EVOQUANT_TIMING_PUBLICATION', str(tmp_path / 'published.json'))
    monkeypatch.setattr(daily_timing, 'DEFAULT_ROOT', tmp_path)
    log = Journal()
    days = pd.bdate_range('2010-01-01', periods=421).strftime('%Y-%m-%d')
    rng = np.random.default_rng(7)
    move = rng.normal(.001, .015, (420, 9)) + .012*np.sin((np.arange(420)[:, None] + np.arange(9))/4)
    symbols = list('ABCDEFGHI')
    close = pd.DataFrame(np.exp(move.cumsum(axis=0)), index=days[:-1], columns=symbols)
    opening = close.shift().fillna(1.)
    panel_data = Panel(opening, np.maximum(opening, close), np.minimum(opening, close),
                       close, close*100, close.A, close.B, close.C)
    engine = study.V2Engine.__new__(study.V2Engine)
    engine.root, engine.history, engine.identity = tmp_path, None, 'frozen'
    engine.panel, engine.baselines, engine._reference = panel_data, {}, (close < opening).astype(float)
    monkeypatch.setattr(study, 'snapshot', lambda *_: 'frozen')
    monkeypatch.setattr(publication, 'snapshot', lambda *_: 'frozen')
    monkeypatch.setattr(publication, 'load', lambda *_: panel_data)
    engine.register(log, study.V2Ticket(id='s', track='timing', objective='测试', title='测试',
                                        budget=1, evaluation='v2'))
    formula = 'where(close>mean(close,5),1,0)' + getattr(request, 'param', '')
    version = engine.execute(log, 's', Proposal(hypothesis='趋势', formula=formula))
    assert log.raw('s')['selected'] == version

    anchor, tomorrow = map(date.fromisoformat, days[-2:])
    manifest = dict(symbol_split={'train': symbols, 'validation': []},
                    coverage={sym: {'last': str(anchor)} for sym in symbols})
    monkeypatch.setattr(daily_timing, 'read_manifest', lambda *_: manifest)
    monkeypatch.setattr(daily_timing, 'market_sessions', lambda *_: [anchor, tomorrow])
    monkeypatch.setattr(daily_timing, 'latest_completed_session', lambda *_: anchor)
    monkeypatch.setattr(daily_timing, 'quote_count', lambda *_: len(symbols))
    rows = [(sym, d, 10., 10., 10., 10., 100., 'fixture') for sym in symbols for d in days[-2:]]
    monkeypatch.setattr(daily_timing, '_quote_window', lambda *a, **k: ('revision', rows))
    etf = [SimpleNamespace(symbol=s, session=d, close=10.)
           for d in (anchor, tomorrow) for s in ('SPY', 'QQQ')]
    monkeypatch.setattr(daily_timing, 'YahooFinanceProvider',
                        lambda: SimpleNamespace(sync_bars=lambda *_: etf))
    return log, version, anchor, tomorrow


def test_locked_v2_preview_explicit_activation_and_daily_refresh(locked_v2, tmp_path, monkeypatch):
    from evoquant.research.inputs import save
    from evoquant.services import daily_timing

    log, version, anchor, tomorrow = locked_v2
    state = log.raw('s')
    preview = tmp_path / 'preview.json'
    result = daily_timing.generate('s', version, anchor)
    save(preview, result)
    assert not daily_timing.publication_path().exists()
    with pytest.raises(ValueError, match='预览'):
        daily_timing.activate(preview, 's', version, 'wrong', anchor)
    daily_timing.activate(preview, 's', version, result['publication_id'], anchor)
    monkeypatch.setattr(daily_timing, 'latest_completed_session', lambda *_: tomorrow)
    assert daily_timing.refresh(tomorrow)
    data = daily_timing.read_publication()
    assert (data['version'], data['engine'], data['as_of_date']) == (version, state['protocol'], str(tomorrow))
    assert data['history']['A']['candles'][-1][0] == str(tomorrow)
    assert data['artifact'] == state['rounds'][0]['artifact']
    assert log.raw('s') == state
    monkeypatch.setattr(daily_timing, '_matches_quotes', lambda *_: False)
    monkeypatch.setattr(daily_timing, 'generate', lambda *_: dict(data, artifact='changed'))
    with pytest.raises(ValueError, match='归档'):
        daily_timing.refresh(tomorrow)
    assert daily_timing.read_publication()['publication_id'] == data['publication_id']


@pytest.mark.parametrize('count', [None, 0, 9], ids=['syncing', 'withdrawn', 'corrected'])
def test_activation_rechecks_quotes_after_building_index(locked_v2, tmp_path, monkeypatch, count):
    from evoquant.research.inputs import save
    from evoquant.services import daily_timing

    _, version, _, day = locked_v2
    monkeypatch.setattr(daily_timing, 'latest_completed_session', lambda *_: day)
    preview = tmp_path / 'preview.json'
    result = daily_timing.generate('s', version, day)
    save(preview, result)
    save(daily_timing.publication_path(), {'publication_id': 'previous'})
    index = daily_timing.build_publication_index

    def change_while_indexing(path):
        size = index(path)
        monkeypatch.setattr(daily_timing, 'quote_count', lambda *_: count)
        if count:
            monkeypatch.setattr(daily_timing, '_quote_window', lambda *a, **k: ('corrected', []))
        return size

    monkeypatch.setattr(daily_timing, 'build_publication_index', change_while_indexing)
    with pytest.raises(ValueError, match='重新预览'):
        daily_timing.activate(preview, 's', version, result['publication_id'], day)
    assert daily_timing.read_publication() == {'publication_id': 'previous'}


def test_frozen_end_activation_and_refresh_do_not_require_incremental_bars(locked_v2, tmp_path, monkeypatch):
    from evoquant.research.inputs import save
    from evoquant.services import daily_timing

    _, version, anchor, _ = locked_v2
    monkeypatch.setattr(daily_timing, 'quote_count', lambda *_: 0)
    monkeypatch.setattr(daily_timing, '_quote_window', lambda *a, **k: ('empty', []))
    preview = tmp_path / 'preview.json'
    result = daily_timing.generate('s', version, anchor)
    save(preview, result)
    daily_timing.activate(preview, 's', version, result['publication_id'], anchor)
    assert not daily_timing.refresh(anchor)
    assert daily_timing.read_publication()['publication_id'] == result['publication_id']


@pytest.mark.parametrize('locked_v2', [' + 0*vix'], indirect=True)
def test_locked_v2_cannot_publish_without_incremental_vix(locked_v2, monkeypatch):
    from evoquant.services import daily_timing

    _, version, _, tomorrow = locked_v2
    monkeypatch.setattr(daily_timing, 'load_increment', lambda *_: {})
    with pytest.raises(ValueError, match='VIX'):
        daily_timing.generate('s', version, tomorrow)
    assert not daily_timing.publication_path().exists()


def test_locked_v2_rechecks_limits_rank_and_archive_on_activation(locked_v2, tmp_path):
    from evoquant.research.inputs import save
    from evoquant.services import daily_timing

    log, version, anchor, _ = locked_v2
    state = log.raw('s')
    for change in (dict(max_drawdown=.25), dict(min_improvement=.003), dict(evaluation=None)):
        with pytest.raises(ValueError):
            publication.locked_model(dict(state, **change), version)
    result = daily_timing.generate('s', version, anchor)
    preview = tmp_path / 'preview.json'
    save(preview, result)
    with log.edit('s') as s:
        s['rounds'][0]['rank'][0] += 1
    with pytest.raises(ValueError, match='V2'):
        daily_timing.activate(preview, 's', version, result['publication_id'], anchor)
    with log.edit('s') as s:
        s['rounds'][0]['rank'] = state['rounds'][0]['rank']
    (log.folder('s') / version / 'stocks.zip').write_bytes(b'changed')
    with pytest.raises(ValueError, match='成交'):
        daily_timing.activate(preview, 's', version, result['publication_id'], anchor)
    assert not daily_timing.publication_path().exists()


def test_locked_report_only_reads_existing_details(locked_v2, tmp_path):
    log, version, *_ = locked_v2
    model, report = publication.locked_report(log, tmp_path, 's', version)
    assert model.formula == log.raw('s')['rounds'][0]['changes']
    assert report['evaluation_v2']['qualified'] is True
    archive = log.folder('s') / version / 'stocks.zip'
    archive.unlink()
    with pytest.raises(ValueError, match='训练成交'):
        publication.locked_report(log, tmp_path, 's', version)
    assert not archive.exists()
    assert not (tmp_path / 'published.json').exists()


def test_check_locked_replays_only_training_and_never_writes_publication(locked_v2, tmp_path, monkeypatch, capsys):
    import json
    import sys
    from tools import refresh_study_signals as command

    log, version, _, _ = locked_v2
    before = log.raw('s')
    monkeypatch.setattr(sys, 'argv', ['refresh_study_signals.py', '--check-locked', '--replay'])
    command.main()
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 1 and rows[0]['version'] == version and rows[0]['eligible_for_preview']
    assert rows[0]['fills'] > 0 and rows[0]['symbols'] == 9
    assert log.raw('s') == before
    assert not list(tmp_path.glob('published*'))

    (log.folder('s') / version / 'stocks.zip').write_bytes(b'invalid')
    command.main()
    blocked, = json.loads(capsys.readouterr().out)
    assert not blocked['eligible_for_preview'] and '训练成交文件' in blocked['reason']
    assert not list(tmp_path.glob('published*'))


@pytest.mark.parametrize('locked_v2', [' + 0*vix'], indirect=True)
def test_check_locked_explains_vix_and_disallows_activation(locked_v2, tmp_path, monkeypatch, capsys):
    import json
    import sys
    from tools import refresh_study_signals as command

    monkeypatch.setattr(sys, 'argv', ['refresh_study_signals.py', '--check-locked'])
    command.main()
    row, = json.loads(capsys.readouterr().out)
    assert row['eligible_for_preview'] and row['requires_vix']
    for invalid in (['--check-locked', '--activate', 'a'], ['--check-locked', '--daily'], ['--daily', '--replay']):
        monkeypatch.setattr(sys, 'argv', ['refresh_study_signals.py', *invalid])
        with pytest.raises(SystemExit):
            command.main()
    assert not list(tmp_path.glob('published*'))


def test_vix_increment_strictly_lags_one_stock_session():
    p = panel([100., 100.])
    dates = ['2020-01-02', '2020-01-03', '2020-01-06']
    bars = [('ABC', d, 50., 50., 50., 50., 1., 'src') for d in dates]
    etfs = {s: dict.fromkeys(dates, 50.) for s in ('SPY', 'QQQ')}
    vix = {dates[0]: 14., dates[1]: 19.}
    out = publication.extend(p, dates, bars, etfs, vix=vix)
    assert out.vix.iloc[:2].equals(p.vix)
    assert out.vix.iloc[2:].tolist() == [14., 19.]
    for invalid in ({}, {dates[0]: 14.}, dict(vix, **{dates[2]: 12.}), dict(vix, **{dates[1]: np.nan})):
        with pytest.raises(ValueError, match='VIX'):
            publication.extend(p, dates, bars, etfs, vix=invalid)


@pytest.mark.parametrize('locked_v2', [' + 0*vix'], indirect=True)
def test_vix_preview_requires_fresh_inputs_on_activation_and_daily(locked_v2, tmp_path, monkeypatch):
    from evoquant.research.inputs import save
    from evoquant.services import daily_timing

    _, version, anchor, day = locked_v2
    preview = tmp_path / 'preview.json'
    path = daily_timing.publication_path()
    monkeypatch.setattr(daily_timing, 'latest_completed_session', lambda *args: day)
    prices = {str(anchor): 17.5}
    monkeypatch.setattr(daily_timing, 'load_increment', lambda root, dates: prices, raising=False)
    first = daily_timing.generate('s', version, day)
    save(preview, first)
    prices[str(anchor)] = 19.
    with pytest.raises(ValueError, match='VIX'):
        daily_timing.activate(preview, 's', version, first['publication_id'], day)
    assert not path.exists()
    prices[str(anchor)] = 17.5
    daily_timing.activate(preview, 's', version, first['publication_id'], day)
    assert not daily_timing.refresh(day)
    prices[str(anchor)] = 19.
    assert daily_timing.refresh(day)
    corrected = daily_timing.read_publication()
    assert corrected['vix_fingerprint'] != first['vix_fingerprint']
    prices.clear()
    with pytest.raises(ValueError, match='VIX'):
        daily_timing.refresh(day)
    assert daily_timing.read_publication()['publication_id'] == corrected['publication_id']
