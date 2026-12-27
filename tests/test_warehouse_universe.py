"""研究只读取当时已经生效且可知的完整行业和成分清单。"""
import json

import pandas as pd
import pytest

from evoquant.domain import Market
from evoquant.storage import PostgreSQLStore

DAYS = pd.Index(['2025-01-02', '2025-01-03', '2025-01-06', '2025-01-07'])
SYMBOLS = pd.Index(['AAA', 'BBB'])
FIRST = dict(symbol='AAA', security_id='id-1', listed_on='2021-03-05',
             sector='Energy', index_membership='SP500')
SECOND = dict(FIRST, symbol='BBB', security_id='id-2', sector='Tech')


def snapshot(**kwargs):
    return dict(dict(market='US', source='fixture', classification='GICS-v1',
                     effective_on='2025-01-02', known_on='2025-01-02',
                     valid_through='2025-01-09', members=[FIRST]), **kwargs)


def write(tmp_path, *rows):
    path = tmp_path / 'history.jsonl'
    path.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
    return path


def test_two_clocks_corrections_and_complete_removals(tmp_path):
    from evoquant.warehouse.universe import load_history

    correction = snapshot(known_on=DAYS[1], members=[dict(FIRST, sector='Other')])
    future = snapshot(effective_on=DAYS[2], known_on=DAYS[0], members=[SECOND])
    delayed = snapshot(effective_on=DAYS[2], known_on=DAYS[3],
                       members=[dict(SECOND, sector='Services')])
    members, sectors = load_history(write(tmp_path, snapshot(), correction, future, delayed), DAYS, SYMBOLS)
    pd.testing.assert_frame_equal(members, pd.DataFrame(
        [[True, False], [True, False], [False, True], [False, True]], index=DAYS, columns=SYMBOLS))
    assert sectors.to_numpy().tolist() == [
        ['Energy', ''], ['Other', ''], ['', 'Tech'], ['', 'Services']]
    assert sectors.index.equals(DAYS) and sectors.columns.equals(SYMBOLS)
    prefix = load_history(write(tmp_path, snapshot(), correction), DAYS[:2], SYMBOLS)
    pd.testing.assert_frame_equal(prefix[1], sectors.iloc[:2])


def test_listing_delisting_and_verified_mapped_renaming(tmp_path):
    from evoquant.warehouse.universe import load_history

    rows = [
        snapshot(members=[dict(FIRST, delisted_on=DAYS[2]), dict(SECOND, listed_on=DAYS[1])]),
        snapshot(effective_on=DAYS[3], members=[
            dict(SECOND, symbol='CCC', series_symbol='BBB', listed_on=DAYS[1])]),
    ]
    members, _ = load_history(write(tmp_path, *rows), DAYS, SYMBOLS)
    assert members.to_numpy().tolist() == [[True, False], [True, True], [False, True], [False, True]]


@pytest.mark.parametrize('rows,pattern', [
    ([], '空'),
    ([snapshot(market='CN')], '市场'),
    ([snapshot(known_on=DAYS[1])], DAYS[0]),
    ([snapshot(valid_through=DAYS[1])], DAYS[2]),
    ([snapshot(), snapshot(effective_on=DAYS[1], valid_through=DAYS[2])], DAYS[3]),
    ([snapshot(), snapshot()], '重复'),
    ([snapshot(members=[FIRST, FIRST])], '重复'),
    ([snapshot(members=[dict(FIRST, sector='')])], 'sector'),
    ([snapshot(members=[dict(FIRST, sector='nan')])], '行业'),
    ([snapshot(members=[dict(FIRST, delisted_on='2019-01-01')])], '退市'),
    ([snapshot(), snapshot(effective_on=DAYS[1], members=[dict(FIRST, security_id='other')])], '复用'),
    ([snapshot(), snapshot(effective_on=DAYS[1], members=[dict(FIRST, symbol='BBB')])], '行情列'),
    ([snapshot(members=[dict(FIRST, symbol='ZZZ')])], '覆盖'),
])
def test_reject_unknown_or_ambiguous_inputs(tmp_path, rows, pattern):
    from evoquant.warehouse.universe import load_history

    with pytest.raises(ValueError, match=pattern):
        load_history(write(tmp_path, *rows), DAYS, SYMBOLS)


def test_persisted_history_roundtrip_is_immutable_and_atomic(tmp_path):
    store = PostgreSQLStore()
    from evoquant.services.universe_history import export_history, import_history

    source = write(tmp_path, snapshot())
    assert import_history(store, source, Market.US) == 1
    assert import_history(store, source, Market.US) == 0
    write(tmp_path, snapshot(effective_on=DAYS[2]), snapshot(members=[SECOND]))
    with pytest.raises(ValueError, match='冲突'):
        import_history(store, source, Market.US)
    output = tmp_path / 'export.jsonl'
    assert export_history(store, output, Market.US) == 1
    assert json.loads(output.read_text()) == snapshot()
    with pytest.raises(FileExistsError):
        export_history(store, output, Market.US)
    with pytest.raises(ValueError, match='没有'):
        export_history(store, tmp_path / 'obs.jsonl', Market.US, observations=True)


def test_only_known_active_members_contribute_to_coverage(tmp_path):
    from evoquant.warehouse.universe import load_history

    source = write(tmp_path, snapshot(members=[FIRST, dict(SECOND, delisted_on=DAYS[2])]))
    coverage = []
    load_history(source, DAYS, SYMBOLS[:1], coverage=coverage)
    assert [row['coverage'] for row in coverage] == [0.5, 0.5, 1., 1.]
    assert [row['sectors'] for row in coverage] == [1] * 4
    assert [row['date'] for row in coverage] == list(DAYS)


def test_portfolio_always_receives_training_overlap_coverage(tmp_path):
    from evoquant.warehouse.universe import load_history

    source = write(tmp_path, snapshot(members=[FIRST, dict(SECOND, listed_on=DAYS[1])]))
    members, _ = load_history(source, DAYS, SYMBOLS[:1])
    assert members.attrs['coverage'] == [1., .5, .5, .5]


def test_separate_imports_cannot_poison_the_existing_history(tmp_path):
    from evoquant.services.universe_history import export_history, import_history

    store = PostgreSQLStore()
    assert import_history(store, write(tmp_path, snapshot()), Market.US) == 1
    reused = snapshot(effective_on=DAYS[1], members=[dict(FIRST, security_id='unrelated')])
    with pytest.raises(ValueError, match='身份'):
        import_history(store, write(tmp_path, reused), Market.US)
    assert export_history(store, tmp_path / 'safe.jsonl', Market.US) == 1
