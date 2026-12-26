"""验证组合分数、数值门槛及训练归档重评的独立性。"""
import json
from copy import deepcopy
from pathlib import Path

import numpy as np
import pytest

from evoquant.lab.artifacts import archive
from evoquant.lab.portfolio.metrics import measure
from evoquant.lab.portfolio_exploration.scoring import evaluate, reassess


def sample() -> dict:
    metrics = dict(annual=.16, excess=.05, max_drawdown=.20, underwater_days=252,
                   exposure=.4, turnover=40., winning_folds=2, worst_fold_excess=-.10,
                   unsettled=0.)
    return dict(
        metrics=metrics, baseline=dict(annual=.11, turnover=80.),
        groups=dict(SPY=dict(annual=.11, max_drawdown=.30, underwater_days=504),
                    C=dict(annual=.04), G0=dict(annual=.24, max_drawdown=.30),
                    G=dict(annual=.14, max_drawdown=.20), H=metrics),
        group='H', stress=dict(double=dict(annual=.135)), matched_annual=.14,
        sector_mode='fixed', eligible=False, limitations=['固定股票池'],
        risk=dict(unknown_days=0), folds=[{}, {}, {}],
    )


def test_score_uses_matched_unfiltered_selection_and_separate_data_gate():
    report = sample()
    before = deepcopy(report)
    result = evaluate(report, report['baseline'])
    assert report == before
    assert result['passed'] and not result['data_eligible'] and not result['reasons']
    assert result['selection_edge'] == pytest.approx(0.)
    assert result['selection_source'] == 'matched'
    assert result['annual_double'] == .135
    expected = [75., 75., 50., 50., (37.5 + 200/3)/2, (75. + 62.5)/2]
    assert result['dimensions'] == pytest.approx(dict(zip(
        ('收益能力', '风险控制能力', '选股能力', '市场仓位管理', '跨周期稳定性', '交易效率'),
        expected, strict=True)))
    weights = dict(growth=[35, 15, 25, 10, 10, 5], balanced=[25, 25, 20, 10, 15, 5],
                   defensive=[15, 35, 10, 15, 20, 5])
    for style, values in weights.items():
        assert result['scores'][style] == pytest.approx(np.dot(expected, values) / 100)
    del report['matched_annual']
    legacy = evaluate(report, report['baseline'])
    assert legacy['selection_edge'] == pytest.approx(.1)
    assert legacy['matched_annual'] is None and 'G-C' in ''.join(legacy['limitations'])
    assert legacy['selection_source'] != 'matched'


def test_cost_and_original_gates_are_strict_and_independent_of_data():
    report = sample()
    report.update(eligible=True, sector_mode='historical', limitations=[])
    assert evaluate(report, report['baseline'])['data_eligible']
    for key, value in [('excess', 0.), ('annual', .11 + .002), ('winning_folds', 1),
                       ('max_drawdown', .301), ('exposure', .19)]:
        revised = deepcopy(report)
        revised['metrics'][key] = value
        assert not evaluate(revised, report['baseline'])['passed'], key
    report['stress']['double']['annual'] = .11
    result = evaluate(report, report['baseline'])
    assert not result['passed'] and result['data_eligible']
    assert '双倍' in ''.join(result['reasons'])
    report['metrics']['unsettled'] = 5.
    assert not evaluate(report, report['baseline'])['data_eligible']
    report['stress']['double']['annual'] = float('nan')
    with pytest.raises(ValueError):
        evaluate(report, report['baseline'])


def test_slow_recovery_and_high_turnover_reduce_scores_even_with_same_return():
    report = sample()
    old = evaluate(report, report['baseline'])
    report['metrics'].update(underwater_days=20_000, turnover=10_000.)
    updated = evaluate(report, report['baseline'])
    for key in ('风险控制能力', '交易效率'):
        assert 0 <= updated['dimensions'][key] < old['dimensions'][key]
    assert all(0 <= score <= 100 for score in updated['scores'].values())
    assert updated['scores']['defensive'] < old['scores']['defensive']


def test_missing_or_impossible_data_cannot_create_a_passing_score():
    report = sample()
    report['metrics']['winning_folds'] = 4
    with pytest.raises(ValueError, match='分段'):
        evaluate(report, report['baseline'])
    report['metrics']['winning_folds'] = 2
    report['baseline']['turnover'] = 0.
    result = evaluate(report, report['baseline'])
    assert result['turnover_drop'] == -1
    report['metrics']['turnover'] = 0.
    assert evaluate(report, report['baseline'])['turnover_drop'] == 0


def freeze(root: Path, name: str, count: int, corrupt: str = '') -> None:
    days = [f'2026-01-{i:02}' for i in range(1, 16)]
    nav = 100. * (1.0006 ** np.arange(16))
    spy = 100. * (1.0004 ** np.arange(16))
    metrics, folds = measure(nav, spy, days, 3)
    metrics.update(turnover=20., unsettled=0.)
    curve = [dict(session=d, equity=float(nav[i]), spy=float(spy[i]))
             for i, d in enumerate(days, 1)]
    if corrupt == 'curve':
        curve[-1]['equity'] += 1.
    if corrupt == 'folds':
        folds[0]['benchmark'] += .01
    folder = root / 'studies' / name
    report = sample()
    report.pop('matched_annual')
    report.update(curve=curve, folds=folds, metrics=metrics, config=dict(initial_cash=100., folds=3),
                  snapshot='frozen', engine='old')
    report['groups'].update(H=metrics, SPY=measure(spy, spy, days, 3)[0])
    if corrupt == 'spy':
        report['groups']['SPY']['max_drawdown'] += .05
    rows = []
    for i in range(count):
        version = f'v{i}'
        report['version'] = version
        artifact = archive(folder / version, report, None, None)
        rows.append(dict(version=version, metrics=metrics, baseline=report['baseline'],
                         artifact=artifact, hypothesis='对照', qualified=False))
    state = dict(id=name, track='portfolio', protocol='old', snapshot='frozen', rounds=rows,
                 status='no_candidate', max_drawdown=.30, min_improvement=.002)
    (folder / 'state.json').write_text(json.dumps(state))


def test_reassess_only_reads_two_archives_and_verifies_files(tmp_path):
    freeze(tmp_path, 'leaders-study', 3)
    freeze(tmp_path, 'codex-selection', 1)
    other = tmp_path / 'studies' / 'unrelated'
    other.mkdir()
    (other / 'state.json').write_text('不可读')
    before = {p: p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}
    rows = reassess(tmp_path)
    assert len(rows) == 4 and rows[-1]['study'] == 'codex-selection'
    assert all(row['metrics'] and row['version'] and not row['evaluation']['data_eligible']
               for row in rows)
    json.dumps(rows, allow_nan=False)
    assert before == {p: p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}
    (tmp_path / 'studies' / 'leaders-study' / 'v1' / 'report.gz').write_bytes(b'!')
    with pytest.raises(RuntimeError, match='校验'):
        reassess(tmp_path)


@pytest.mark.parametrize('field', ['curve', 'folds', 'spy'])
def test_reassess_rejects_inconsistent_archived_numbers(tmp_path, field):
    freeze(tmp_path, 'leaders-study', 3, field)
    freeze(tmp_path, 'codex-selection', 1)
    with pytest.raises(ValueError, match='不一致'):
        reassess(tmp_path)


def test_reassess_rejects_partial_or_duplicated_history(tmp_path):
    freeze(tmp_path, 'leaders-study', 3)
    freeze(tmp_path, 'codex-selection', 1)
    path = tmp_path / 'studies' / 'leaders-study' / 'state.json'
    state = json.loads(path.read_text())
    for replacement in (state['rounds'][:2], state['rounds'][:1] * 3):
        path.write_text(json.dumps(dict(state, rounds=replacement)))
        with pytest.raises(ValueError, match='版本'):
            reassess(tmp_path)
