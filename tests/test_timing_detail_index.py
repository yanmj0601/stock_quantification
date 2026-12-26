"""验证正式机器人快照可选索引与原始读取一致。"""
import json

import pytest

from evoquant.research.inputs import digest, save
from evoquant.services import timing_publication as publications


def publication():
    day = '2025-01-02'
    return dict(name='状态·中文', publication_id='id-1', as_of_date=day, history={
        'A': dict(candles=[[day, 12, 13, 10, 11]], points=[
            dict(session=day, kind='trigger', side='buy', reason='引号"与括号 }')] ),
        'BB': dict(candles=[['2025-01-01', 1, 2, 3, 4]], points=[]),
    }, robot_default=True)


@pytest.mark.parametrize('options', [{}, dict(indent=2, ensure_ascii=False)])
def test_publication_pinned_history_and_precomputed_states(tmp_path, monkeypatch, options):
    path = tmp_path / 'published.json'
    monkeypatch.setenv('EVOQUANT_TIMING_PUBLICATION', str(path))
    snapshot = publication()
    path.write_bytes(json.dumps(snapshot, **options).replace('\n', '\r\n').encode())
    original = digest(path)
    assert publications.read_publication() == snapshot
    assert publications.build_publication_index() == 2
    assert digest(path) == original
    indexed = publications.read_publication()
    history = indexed['history']
    with monkeypatch.context() as patch:
        patch.setattr(type(history), '__getitem__', lambda *a: pytest.fail('无需逐股解析历史'))
        assert publications.publication_signal(indexed, 'A', snapshot['as_of_date']) == '开多'
        assert publications.publication_signal(indexed, 'BB', snapshot['as_of_date']) is None
        assert publications.publication_signal(indexed, 'MISSING', snapshot['as_of_date']) is None
    assert indexed == snapshot
    assert list(history) == ['A', 'BB']
    assert history.get('MISSING') is None
    changed = dict(snapshot, publication_id='id-2', history={'NEW': dict(points=[], candles=[])})
    save(path, changed, replace=True)
    assert publications.read_publication() == changed
    assert history['A'] == snapshot['history']['A']


def test_invalid_publication_index_reverts_to_ordinary_reader(tmp_path, monkeypatch):
    path = tmp_path / 'published.json'
    monkeypatch.setenv('EVOQUANT_TIMING_PUBLICATION', str(path))
    assert publications.read_publication() is None
    assert publications.build_publication_index() == 0
    save(path, publication())
    publications.build_publication_index()
    index = publications.publication_index_path(path)
    index.write_text('{"broken":true}')
    assert publications.read_publication() == publication()


def test_pool_history_can_survive_stale_snapshot_without_showing_old_signals():
    from evoquant.services.timing_publication import daily_summary, last_fill

    pub = dict(publication(), market='US')
    pub['history']['BB']['points'] = [
        dict(session='2025-01-01', side='buy', kind='fill'),
        dict(session='2025-01-01', side='sell', kind='fill', forced=True)]
    assert last_fill(pub['history']['BB']) == dict(side='buy', session='2025-01-01')
    assert last_fill(pub['history']['A']) is None
    meta, states = daily_summary(pub, pub['as_of_date'])
    assert not meta['stale'] and states == {'A': '开多', 'BB': None}
    for day in ('2025-01-03', ''):
        meta, states = daily_summary(pub, day)
        assert meta['stale'] and states == {'A': None, 'BB': None}
    assert daily_summary(None, '')[1] == {}
    assert daily_summary(dict(pub, market='CN'), '2025-01-02')[1] == {}
