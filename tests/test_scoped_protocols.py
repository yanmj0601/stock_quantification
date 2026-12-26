"""只对参与本条研究线的代码和任务门槛重新生成执行协议。"""
from pathlib import Path

import pytest

from evoquant.lab import runner
from evoquant.lab.evaluation_v2 import study


def identities() -> dict[str, str]:
    base = dict(track='timing', slot='model', max_drawdown=.30, min_improvement=.002)
    return {
        'model': study.protocol_for(base),
        'exit': study.protocol_for(dict(base, slot='exit')),
        'portfolio': study.protocol_for(dict(base, track='portfolio', slot='rank')),
        'v2': study.protocol_for(dict(base, evaluation='v2')),
        'exit_v2': study.protocol_for(dict(base, slot='exit', evaluation='v2')),
    }


@pytest.mark.parametrize(('changed', 'affected'), [
    ('portfolio/engine.py', {'portfolio'}),
    ('portfolio/ledger.py', {'portfolio'}),
    ('services/strength.py', {'portfolio'}),
    ('timing.py', {'model', 'exit', 'v2', 'exit_v2'}),
    ('exit_rules.py', {'exit', 'exit_v2'}),
    ('reference_positions.py', {'portfolio', 'exit', 'exit_v2'}),
    ('evaluation_v2/rules.py', {'v2', 'exit_v2'}),
    ('evaluation_v2/profile.py', {'v2', 'exit_v2'}),
    ('evaluation_v2/batch.py', set()),
    ('research/segments.py', {'model', 'exit', 'portfolio', 'v2', 'exit_v2'}),
    ('research/registry.py', {'model', 'exit', 'portfolio', 'v2', 'exit_v2'}),
    ('research/inputs.py', {'model', 'exit', 'portfolio', 'v2', 'exit_v2'}),
    ('services/timing_experiment.py', {'model', 'exit', 'portfolio', 'v2', 'exit_v2'}),
    ('formula.py', {'model', 'exit', 'portfolio', 'v2', 'exit_v2'}),
])
def test_changes_affect_only_consuming_studies(monkeypatch, changed, affected):
    before = identities()
    digest = runner.digest

    def revised(path: Path) -> str:
        return 'modified' if path.as_posix().endswith('/' + changed) else digest(path)

    monkeypatch.setattr(runner, 'digest', revised)
    monkeypatch.setattr(study, 'digest', revised)
    after = identities()
    assert {key for key in before if after[key] != before[key]} == affected


def test_different_execution_scopes_have_distinct_protocols():
    values = identities()
    assert len(set(values.values())) == len(values)
    assert runner.protocol() == values['model']


@pytest.mark.parametrize(('track', 'changed'), [
    ('timing', 'exit_rules.py'),
    ('portfolio', 'portfolio/metrics.py'),
    ('timing', 'evaluation_v2/rules.py'),
    ('timing', 'evaluation_v2/batch.py'),
])
def test_reassessment_stops_when_used_code_changes_mid_run(tmp_path, monkeypatch, track, changed):
    from types import SimpleNamespace

    from evoquant.lab import portfolio, timing
    from evoquant.lab.artifacts import archive
    from evoquant.lab.evaluation_v2 import batch
    from evoquant.research.inputs import save
    from test_lab_evaluation_v2 import frozen_round

    panel, replay, log, folder, state, row = frozen_round(tmp_path)
    if track == 'timing':
        report = timing.diagnostics(panel, replay)
        report['stress'] = dict(zero=0., double=0.)
    else:
        report = portfolio.run(panel)
    report.update(version='r2', snapshot='prices', engine='earlier', baseline=report['metrics'])
    artifact = archive(folder.parent / 'r2', report, panel, replay if track == 'timing' else None)
    row.update(version='r2', metrics=report['metrics'], baseline=report['baseline'], artifact=artifact,
               hypothesis='复算', qualified=False, reasons=[])
    state.update(track=track, slot='exit' if track == 'timing' else 'rank', title='测试', objective='复核',
                 status='no_candidate', budget=1, used=1, selected=None, updated_at='2026-01-01',
                 max_drawdown=.3, min_improvement=.002)
    save(folder.parent / 'state.json', state, replace=True)
    engine = SimpleNamespace(identity='prices', root=tmp_path, history=None, panel=panel, signals=replay.signals)
    monkeypatch.setattr(batch, 'snapshot', lambda *_: engine.identity)
    digest = runner.digest
    read = batch.verified_report

    def revised(path: Path) -> str:
        return 'modified' if path.as_posix().endswith('/' + changed) else digest(path)

    def read_then_change(*args):
        result = read(*args)
        for module in (runner, study, batch):
            monkeypatch.setattr(module, 'digest', revised)
        return result

    monkeypatch.setattr(batch, 'verified_report', read_then_change)
    with pytest.raises(RuntimeError, match='停止出榜'):
        batch.evaluate(engine, log)
