"""仅在临时目录验证模拟快照并发替换和收盘后行情修订。"""
from datetime import date

import pytest

from evoquant.research.inputs import fingerprint, save
from evoquant.research.release import promote_preview
from evoquant.services import daily_timing

DAY = date(2026, 12, 23)
ANCHOR = '2026-12-18'


def _sample(stamp: str, price: float, version: str = 'v1') -> dict:
    history = dict(ABC=dict(candles=[[stamp, price, price, price, price]], points=[]))
    data = dict(market='US', as_of_date=stamp, robot_default=True, history=history, version=version)
    if version == 'v1':
        data.update(mode='locked_simulation', study_id='study', snapshot='snap',
                    engine='v1', training_end=ANCHOR, quote_count=1)
    return dict(data, publication_id=fingerprint(data))


@pytest.fixture
def publication(tmp_path, monkeypatch):
    path = tmp_path / 'published.json'
    monkeypatch.setenv('EVOQUANT_TIMING_PUBLICATION', str(path))
    monkeypatch.setattr(daily_timing, 'quote_count', lambda *args: 1)
    monkeypatch.setattr(daily_timing, 'latest_completed_session', lambda *args: DAY)
    monkeypatch.setattr(daily_timing, 'market_sessions', lambda market, start, now: [start, DAY])
    return path


def test_states87_and_daily_refresh_share_publication_lock(publication, monkeypatch):
    save(publication, _sample('2026-12-22', 100))
    preview = publication.with_name('preview.json')
    manual = _sample(str(DAY), 110, 'States87')
    save(preview, manual)

    def publish():
        promote_preview(preview, publication, preview_id=manual['publication_id'],
                        version='States87', session=str(DAY), symbols={'ABC'})

    def generate(*args):
        with pytest.raises(RuntimeError, match='执行器正在运行'):
            publish()
        return _sample(str(DAY), 105)

    monkeypatch.setattr(daily_timing, 'generate', generate)
    assert daily_timing.refresh(DAY)
    publish()
    assert not daily_timing.refresh(DAY)
    assert daily_timing.read_publication()['version'] == 'States87'


def test_daily_update_aborts_if_another_writer_replaced_snapshot(publication, monkeypatch):
    save(publication, _sample('2026-12-22', 100))
    manual = _sample(str(DAY), 110, 'States87')
    index = daily_timing.build_publication_index

    def switch_during_indexing(path):
        count = index(path)
        save(publication, manual, replace=True)
        return count

    monkeypatch.setattr(daily_timing, 'build_publication_index', switch_during_indexing)
    monkeypatch.setattr(daily_timing, 'generate', lambda *args: _sample(str(DAY), 105))
    assert not daily_timing.refresh(DAY)
    assert daily_timing.read_publication() == manual


def test_same_day_migrates_legacy_snapshot_and_refreshes_corrected_prices(publication, monkeypatch):
    save(publication, _sample(str(DAY), 100))
    monkeypatch.setattr(daily_timing, 'generate', lambda *args: _sample(str(DAY), 110))
    assert daily_timing.refresh(DAY)
    assert daily_timing.read_publication()['history']['ABC']['candles'][0][-1] == 110


def test_do_not_publish_if_sync_starts_during_replay(publication, monkeypatch):
    original = _sample('2026-12-22', 100)
    save(publication, original)

    def generate(*args):
        monkeypatch.setattr(daily_timing, 'quote_count', lambda *args: None)
        return _sample(str(DAY), 110)

    monkeypatch.setattr(daily_timing, 'generate', generate)
    assert not daily_timing.refresh(DAY)
    assert daily_timing.read_publication() == original


def test_replay_cannot_overwrite_a_correction_arriving_during_calculation(publication, monkeypatch):
    before = _sample('2026-12-22', 100)
    save(publication, before)
    result = _sample(str(DAY), 110)
    result.update(quote_anchors={'ABC': ANCHOR}, quote_fingerprint='first')
    monkeypatch.setattr(daily_timing, 'generate', lambda *args: result)
    monkeypatch.setattr(daily_timing, '_quote_window', lambda *args, **kwargs: ('later', []))
    assert not daily_timing.refresh(DAY)
    assert daily_timing.read_publication() == before


def test_withdrawal_suppresses_invalid_signals_until_valid_quotes_return(publication, monkeypatch):
    from evoquant.services.timing_publication import daily_summary

    before = _sample(str(DAY), 100)
    first = '2026-12-22'
    item = before['history']['ABC']
    item['candles'].insert(0, [first, 90, 90, 90, 90])
    item['spans'] = [[first, str(DAY)]]
    item['points'] = [dict(session=str(DAY), kind='trigger', side='buy', target_weight=1)]
    save(publication, before)
    monkeypatch.setattr(daily_timing, 'quote_count', lambda *args: None)
    assert not daily_timing.refresh(DAY)
    assert daily_timing.read_publication() == before
    monkeypatch.setattr(daily_timing, 'quote_count', lambda *args: 0)
    assert not daily_timing.refresh(date(2026, 12, 24))
    assert daily_timing.read_publication() == before
    assert daily_timing.refresh(DAY)
    blocked = daily_timing.read_publication()
    meta, states = daily_summary(blocked, str(DAY))
    assert meta['stale'] and states == {'ABC': None}
    assert blocked['history']['ABC'] == dict(candles=[[first, 90, 90, 90, 90]],
                                              spans=[[first, first]], points=[])
    assert blocked['publication_id'] != before['publication_id']
    assert not daily_timing.refresh(DAY)
    monkeypatch.setattr(daily_timing, 'quote_count', lambda *args: 1)
    monkeypatch.setattr(daily_timing, 'generate', lambda *args: before)
    assert daily_timing.refresh(DAY)
    assert daily_summary(daily_timing.read_publication(), str(DAY))[1] == {'ABC': '开多'}


def test_partial_correction_removes_stale_signal_but_retains_history(publication, monkeypatch):
    from evoquant.services.timing_publication import daily_summary

    before = _sample(str(DAY), 100)
    before.update(quote_count=2)
    before['history']['XYZ'] = _sample(str(DAY), 90)['history']['ABC']
    save(publication, before)
    corrected = _sample(str(DAY), 100)
    corrected['history']['XYZ'] = _sample('2026-12-22', 90)['history']['ABC']
    monkeypatch.setattr(daily_timing, 'generate', lambda *args: corrected)
    assert daily_timing.refresh(DAY)
    _, states = daily_summary(daily_timing.read_publication(), str(DAY))
    assert states == {'ABC': '等待', 'XYZ': None}


def test_same_day_replay_tracks_quote_changes_and_skips_unchanged_inputs(publication, monkeypatch):
    current = _sample(str(DAY), 100)
    current.update(quote_anchors={'ABC': ANCHOR}, quote_fingerprint='initial')
    save(publication, current)
    revision = 'initial'
    downloads = []

    def generate(*args):
        downloads.append(revision)
        after = _sample(str(DAY), 110)
        after.update(quote_anchors=current['quote_anchors'], quote_fingerprint=revision)
        return after

    monkeypatch.setattr(daily_timing, 'generate', generate)
    monkeypatch.setattr(daily_timing, '_quote_window', lambda *args, **kwargs: (revision, []))
    assert not daily_timing.refresh(DAY)
    revision = 'corrected'
    assert daily_timing.refresh(DAY)
    assert not daily_timing.refresh(DAY)
    assert downloads == ['corrected']
    assert daily_timing.read_publication()['history']['ABC']['candles'][0][-1] == 110


def test_real_quote_window_follows_anchor_gaps_and_same_day_updates(tmp_path, monkeypatch):
    """两只合成股票共用一个冻结窗口。验证真实 PostgreSQL、重放、索引与查询。"""

    from evoquant.lab.artifacts import archive
    from evoquant.lab.control import Journal, Proposal, Ticket
    from evoquant.lab.formula import calculate
    from evoquant.lab.runner import Engine, FEE
    from evoquant.lab.timing import simulate
    from evoquant.research.inputs import digest
    from evoquant.services.timing_publication import daily_summary
    from evoquant.storage import PostgreSQLStore
    from test_market_data import FakeProvider, _bar

    store = PostgreSQLStore()

    def query(sql, params):
        with store.connection() as conn, conn.raw_conn.cursor() as cursor:
            cursor.execute(sql, params)
            return cursor.fetchall()

    path = tmp_path / 'published.json'
    monkeypatch.setenv('EVOQUANT_TIMING_PUBLICATION', str(path))
    monkeypatch.setenv('EVOQUANT_LAB_ROOT', str(tmp_path / 'lab'))
    monkeypatch.setattr(daily_timing, 'DEFAULT_ROOT', tmp_path)
    monkeypatch.setattr(daily_timing, 'latest_completed_session', lambda *args: DAY)
    monkeypatch.setattr(daily_timing, '_query', query)
    days = ['2026-12-17', ANCHOR, '2026-12-21', '2026-12-22', str(DAY)]
    monkeypatch.setattr(daily_timing, 'market_sessions', lambda *args: list(map(date.fromisoformat, days[1:])))
    source = tmp_path / 'inputs'
    source.mkdir()
    bars = source / 'us-repaired.csv'
    bars.write_text('symbol,session,open,high,low,close,volume\n'
                    f'ABC,{days[0]},100,100,100,100,10\nXYZ,{ANCHOR},100,100,100,100,10\n')
    vix = source / 'vix-research.csv'
    vix.write_text(f'session,close\n2026-12-16,20\n{days[0]},20\n')
    (source / 'etf-benchmarks.csv').write_text('symbol,session,close\n' + ''.join(
        f'{sym},{stamp},100\n' for sym in ('SPY', 'QQQ') for stamp in days[:2]))
    save(source / 'manifest.json', dict(data_sha256=digest(bars), vix_sha256=digest(vix),
         symbol_split={'train': ['ABC'], 'validation': ['XYZ']}, market='US', session_dates=days[:2],
         coverage={'ABC': {'last': days[0]}, 'XYZ': {'last': ANCHOR}}))
    log = Journal()
    engine = Engine(tmp_path)
    engine.register(log, Ticket(id='s', track='timing', title='测试', objective='测试', budget=1))
    idea = Proposal(hypothesis='涨幅', formula='where(close > 105, 1, 0)')
    version = log.start('s', idea)
    replay = simulate(engine.panel, calculate(engine.panel, idea.formula), FEE, reason=idea.hypothesis)
    report = dict(snapshot=engine.identity, version=version, engine=log.raw('s')['protocol'],
                  symbols=['ABC'], curve=[{'session': ANCHOR}], latest_targets={'ABC': None})
    artifact = archive(log.folder('s') / version, report, engine.panel, replay)
    log.finish('s', version, {'annual': .1}, {'annual': .08}, [], idea.formula, artifact)
    etf = FakeProvider([_bar(symbol, date.fromisoformat(stamp), 100)
                        for symbol in ('SPY', 'QQQ') for stamp in days[1:]])
    monkeypatch.setattr(daily_timing, 'YahooFinanceProvider', lambda: etf)

    def put(symbol, stamp, close):
        with store.connection() as conn:
            conn.execute("""INSERT INTO market_bars
                (symbol,market,session,open,high,low,close,volume,amount,adjusted,suspended,
                 limit_up,limit_down,source,updated_at)
                VALUES (?, 'US', ?, ?, ?, ?, ?, 1000, 100000, 1, 0, 0, 0, 'fixture', '2026-12-23T22:00:00Z')
                ON CONFLICT (symbol,market,session) DO UPDATE
                SET open=excluded.open,high=excluded.high,low=excluded.low,close=excluded.close""",
                         (symbol, stamp, close, close, close, close))

    for symbol, anchor in [('ABC', days[0]), ('XYZ', ANCHOR)]:
        put(symbol, anchor, 100)
        put(symbol, str(DAY), 100)
    save(path, daily_timing.generate('s', version, DAY))
    assert not daily_timing.refresh(DAY)
    assert len(etf.calls) == 1
    put('ABC', str(DAY), 110)
    assert daily_timing.refresh(DAY)
    assert daily_summary(daily_timing.read_publication(), str(DAY))[1]['ABC'] == '开多'
    put('ABC', days[3], 108)
    assert daily_timing.refresh(DAY)
    assert daily_summary(daily_timing.read_publication(), str(DAY))[1]['ABC'] == '持有'
    put('ABC', days[0], 200)
    assert daily_timing.refresh(DAY)
    assert daily_timing.read_publication()['history']['ABC']['candles'][-1][-1] == 55
    assert not daily_timing.refresh(DAY)
    with store.connection() as conn:
        conn.execute("UPDATE market_bars SET suspended=1 WHERE session=? AND symbol='XYZ'", (str(DAY),))
    assert daily_timing.refresh(DAY)
    assert daily_summary(daily_timing.read_publication(), str(DAY))[1] == {'ABC': '等待', 'XYZ': None}
    assert not daily_timing.refresh(DAY)
    assert len(etf.calls) == 5
    with store.connection() as conn:
        conn.execute("""INSERT INTO bar_sync_jobs (id,market,mode,status,batch_size,total_symbols,
                     completed_symbols,success_symbols,failed_symbols,progress,failures,created_at,updated_at)
                     VALUES ('ongoing','US','manual','running',1,1,0,0,0,0,'[]','now','now')""")
        conn.execute("UPDATE market_bars SET updated_at='2026-12-23T20:59:59Z' WHERE session=?", (str(DAY),))
    assert not daily_timing.refresh(DAY)
    assert daily_summary(daily_timing.read_publication(), str(DAY))[1]['ABC'] == '等待'
    with store.connection() as conn:
        conn.execute("UPDATE bar_sync_jobs SET status='success' WHERE id='ongoing'")
    assert daily_timing.refresh(DAY)
    assert daily_summary(daily_timing.read_publication(), str(DAY))[1]['ABC'] is None
    assert len(etf.calls) == 5
    with store.connection() as conn:
        conn.execute("UPDATE market_bars SET updated_at='2026-12-23T21:00:00Z' WHERE session=?", (str(DAY),))
    assert daily_timing.refresh(DAY)
    assert daily_summary(daily_timing.read_publication(), str(DAY))[1]['ABC'] == '等待'
    with store.connection() as conn:
        conn.execute("UPDATE market_bars SET suspended=0, updated_at='2026-12-23T20:59:59Z' "
                     "WHERE session=? AND symbol='XYZ'", (str(DAY),))
        conn.execute("UPDATE market_bars SET updated_at='2026-12-23T23:00:00Z' WHERE symbol='ABC'")
    assert not daily_timing.refresh(DAY)
    assert daily_summary(daily_timing.read_publication(), str(DAY))[1]['XYZ'] is None
    with store.connection() as conn:
        conn.execute("UPDATE market_bars SET updated_at='2026-12-22T20:59:59Z' WHERE session=?", (days[3],))
    assert daily_timing.refresh(DAY)
    assert [row[0] for row in daily_timing.read_publication()['history']['ABC']['candles']] == [days[0], str(DAY)]
