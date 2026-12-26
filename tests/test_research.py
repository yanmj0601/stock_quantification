from datetime import date, timedelta

import numpy as np
import pytest

from evoquant.research.features import market_inputs, prepare
from evoquant.research.robot import Rules, Strategy
from evoquant.services.timing_experiment import DailyBar, replay_block


def sample():
    days = [date(2024, 1, 1) + timedelta(days=i) for i in range(180)]
    def series(step):
        values = [100 + step * i + 8*np.sin(i/9) for i in range(len(days))]
        return {d: DailyBar(d, p, p+.2, p-.6, p, 1000.) for p, d in zip(values, days)}
    return days, {'A': series(.1), 'B': series(-.06)}, {days[0]-timedelta(days=1): 10., **dict.fromkeys(days, 15.)}


def test_uses_previous_vix_and_only_training_universe():
    days, bars, vix = sample()
    x = market_inputs(days, {'A': bars['A']}, vix)
    assert x['count'][-1] == 1
    assert tuple(x['vix'][:2]) == (10., 15.)
    with pytest.raises(ValueError):
        market_inputs(days, bars, {})


def test_prefix_signals_and_no_legacy_base():
    days, bars, vix = sample()
    assert Strategy.__bases__ == (object,)
    def replay(window):
        inputs = prepare(window, bars, market_inputs(window, bars, vix))
        return replay_block(window, bars, Strategy(inputs, Rules()).decide, keep_open=True)
    full = replay(days)
    short = replay(days[:100])
    assert short['symbols']['A']['points']
    for s, row in short['symbols'].items():
        assert row['points'] == [p for p in full['symbols'][s]['points'] if p['session'] <= days[99].isoformat()]


def test_batched_matches_account_even_with_gaps_and_force_exit():
    from evoquant.research.evaluation import reconcile, simulate
    days, bars, vix = sample()
    for i in (9, 50, 178, 179):
        del bars['A'][days[i]]
    x = prepare(days, bars, market_inputs(days, bars, vix))
    for rules in (Rules(), Rules(stop=3, confirm=2, initial=.5, trail=5, wait=3)):
        block = replay_block(days, bars, Strategy(x, rules).decide)
        reconcile(block, *simulate(x, rules, .001, 100000.))


def test_pressure_does_not_block_stop():
    days, bars, vix = sample()
    x = prepare(days, bars, market_inputs(days, bars, vix))
    x['market']['vix'][80] = 28.
    x['signals']['entry'][80] = True
    x['signals']['bear'][80] = False
    x['open'][80, 1] = 200
    action, weight = Strategy(x, Rules()).plan(80, np.array([0., 1.]))
    assert list(action) == [0, 3]
    assert not weight.any()


@pytest.fixture
def window(tmp_path):
    import csv
    from evoquant.research.inputs import digest, save
    days, bars, vix = sample()
    base = tmp_path/'inputs'
    base.mkdir()
    prices, index = base/'us-repaired.csv', base/'vix-research.csv'
    with prices.open('w') as f:
        writer = csv.writer(f)
        writer.writerow(['symbol', 'session', 'open', 'high', 'low', 'close', 'volume'])
        for s, series in bars.items():
            for d, b in series.items():
                writer.writerow([s, d, b.open, b.high, b.low, b.close, b.volume])
    with index.open('w') as f:
        writer = csv.writer(f)
        writer.writerow(['session', 'close'])
        writer.writerows(vix.items())
    save(base/'manifest.json', dict(data_sha256=digest(prices), vix_sha256=digest(index),
         symbol_split={'train': ['A'], 'validation': ['B']}, fee_rate=.001, initial_cash=100000,
         market='US', borrow_rate=.08, etf_closes={}, session_dates=[d.isoformat() for d in days]))
    return tmp_path


def test_lab_uses_only_window_inputs_and_current_rules(window):
    import csv
    from evoquant.lab.data import snapshot
    from evoquant.lab.runner import Engine

    days, _, _ = sample()
    base = window / 'inputs'
    with (base / 'etf-benchmarks.csv').open('w') as stream:
        writer = csv.writer(stream)
        writer.writerow(['symbol', 'session', 'close'])
        for symbol in ('SPY', 'QQQ'):
            writer.writerows((symbol, d, 100 + i) for i, d in enumerate(days))
    engine = Engine(window)
    assert list(engine.panel.close) == ['A']
    assert engine.signals.notna().any().any()
    assert list(window.iterdir()) == [base]
    # 残留的旧批次不参与快照，也不能改变研究输入。
    old = window / 'baseline-v5'
    old.mkdir()
    (old / 'version.json').write_text('invalid')
    assert snapshot(window) == engine.identity
    assert Engine(window).signals.equals(engine.signals)
    (base / 'vix-research.csv').write_text('changed')
    with pytest.raises(ValueError, match='摘要'):
        Engine(window)


def test_preview_from_quotes_only_has_no_legacy_source(window, monkeypatch):
    import json
    import sys
    from tools.refresh_timing_payoff_robot import main
    from evoquant.research.registry import version

    monkeypatch.setattr(sys, 'argv', ['refresh', '--root', str(window), '--frozen'])
    main()
    data = json.loads((window / 'frozen-preview.json').read_bytes())
    assert data['version'] == version(Rules())
    assert 'experiment_id' not in data
    assert set(data['history']) == {'A', 'B'}
    assert not (window / 'published.json').exists()


def test_versioned_batch_and_resume(window):
    import json
    from evoquant.research.inputs import digest
    from evoquant.research.experiments import run
    tmp_path = window
    run(tmp_path, 'baseline-v5')
    before = digest(tmp_path/'baseline-v5/result-report.json')
    plan = [{'trail': 3}, {'stop': 4}]
    run(tmp_path, 'first', plan, through=1)
    folder = tmp_path/'first'
    assert not (folder/'selection.json').exists()
    with pytest.raises(ValueError):
        run(tmp_path, 'first', list(reversed(plan)))
    run(tmp_path, 'first', plan, freeze_only=True)
    assert (folder/'selection.json').exists() and not (folder/'result-report.json').exists()
    run(tmp_path, 'first', plan)
    report = folder/'result-report.json'
    data = json.loads(report.read_bytes())
    assert len(data['summary']['train']['relative_rounds']) == 2
    assert 'relative_rounds' not in data['summary']['validation']
    assert set(data['blocks'][1]['symbols']) == {'B'}
    assert len(data['blocks'][0]['symbols']['A']['equity']) == len(data['blocks'][0]['session_dates']) + 1
    assert digest(tmp_path/'baseline-v5/result-report.json') == before
    assert not (tmp_path/'published.json').exists()
    with pytest.raises(FileExistsError):
        run(tmp_path, 'first', plan)
    run(tmp_path, 'child', [{'stress': 25}], parent='first')
    assert json.loads((tmp_path/'child/version.json').read_bytes())['parent'] == 'first'
    states = [{'policy': 'four_states'}, {'policy': 'four_states', 'oversold': True}]
    run(tmp_path, 'states', states, through=1)
    run(tmp_path, 'states', states, freeze_only=True)
    run(tmp_path, 'states', states)
    frozen = json.loads((tmp_path/'states/result-report.json').read_bytes())
    assert frozen['research']['parameters']['policy'] == 'four_states'
    assert '四状态' in frozen['strategy_details']['entry']
    assert frozen['summary']['validation']['reference']['name'] == 'baseline-v5'
    assert len(frozen['summary']['train']['relative_rounds']) == 2
    assert not (tmp_path/'published.json').exists()
    (window/'inputs/vix-research.csv').write_text('changed')
    with pytest.raises(ValueError, match='摘要'):
        run(tmp_path, 'other', plan)


def test_four_state_trade_diagnostics_use_the_same_score_components(window):
    from evoquant.research.experiments import run
    from tools.diagnose_four_states import diagnose

    run(window, 'baseline-v5')
    metrics = run(window, 'states', [{'policy': 'four_states'}, {'policy': 'four_states', 'oversold': True}])
    quick = diagnose(window, 'states')['train']['quick_trades']
    assert quick['score_components'].keys() == metrics['train']['score_components'].keys()
    assert quick['passive'] == metrics['train']['passive']


def test_old_baseline_is_never_selected_implicitly(window):
    from evoquant.research.experiments import run

    run(window, 'baseline-v5')
    (window/'baseline-v5').rename(window/'baseline')
    with pytest.raises(ValueError, match='baseline-v5'):
        run(window, 'child', [{'stop': 4}])
    assert not (window/'child/progress.json').exists()
    with pytest.raises(ValueError):
        run(window, 'baseline')


@pytest.mark.parametrize('key', ['engine_version', 'protocol', 'score', 'benchmarks'])
def test_mixed_reports_cannot_seed_experiments_or_previews(window, key, monkeypatch):
    import json
    import sys
    from evoquant.research.experiments import run
    from tools.refresh_timing_payoff_robot import main

    run(window, 'baseline-v5')
    folder = window/'baseline-v5'
    path = folder/'result-report.json'
    report = json.loads(path.read_bytes())
    if key == 'engine_version':
        report[key] = 'independent-timing-v3'
    elif key == 'score':
        report['summary']['train']['evaluation']['score'] = 999
    else:
        report['research'][key] = 'obsolete'
    path.write_text(json.dumps(report))
    with pytest.raises(ValueError):
        run(window, 'child', [{'stop': 4}], parent='baseline-v5')
    monkeypatch.setattr(sys, 'argv', ['refresh', '--root', str(window), '--batch', 'baseline-v5', '--frozen'])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert not (folder/'preview.json').exists()


@pytest.mark.parametrize('target', ['progress', 'result-report'])
def test_stale_round_scores_cannot_be_reused(window, target):
    import json
    from evoquant.research.experiments import run

    run(window, 'baseline-v5')
    run(window, 'candidate', [{'trail': 3}, {'stop': 4}])
    path = window/'candidate'/f'{target}.json'
    data = json.loads(path.read_bytes())
    if target == 'progress':
        data['rounds'][1]['score'] = 99
    else:
        data['summary']['train']['relative_rounds'][0]['score'] = 99
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match='选优'):
        run(window, 'child', [{'stress': 25}], parent='candidate')
    assert not (window/'child/progress.json').exists()


def test_reject_invalid_and_repeated_parameters():
    from evoquant.research.training import candidates
    for plan in ([], [{'unknown': 1}], [{'stop': 8}], [{'stop': 0}], [{'initial': 1.1}],
                 [{'stress': 20}, {'stress': 20.0}]):
        with pytest.raises(ValueError):
            candidates(Rules(), plan)


def test_pullback_selected_on_training_only(window):
    from evoquant.research.experiments import run
    from evoquant.research.frozen import read_frozen
    from evoquant.research.registry import read_manifest

    run(window, 'baseline-v5')
    plan = [dict(policy='pullback', breadth=0, depth=d, liquid=0) for d in (.5, 1.)]
    run(window, 'pullback-demo', plan, through=1)
    run(window, 'pullback-demo', plan, freeze_only=True)
    folder = window / 'pullback-demo'
    assert (folder / 'selection.json').is_file()
    assert not (folder / 'result-report.json').exists()
    run(window, 'pullback-demo', plan)
    _, cfg, report = read_frozen(folder, read_manifest(window))
    rows = report['summary']['train']['relative_rounds']
    assert cfg.policy == 'pullback'
    assert len(rows) == 2 and sum(row['selected'] for row in rows) == 1
    assert 'relative_rounds' not in report['summary']['validation']
    assert set(report['blocks'][1]['symbols']) == {'B'}
    assert not (window / 'published.json').exists()


def test_protection_experiment_training_window_and_checkpoint(window):
    import json
    from evoquant.research.experiments import run
    from evoquant.research.protection_study import run_protection

    run(window, 'baseline-v5')
    plan = [{'enter': 'm5', 'leave': 'm10'}, {'enter': 'd5', 'leave': 'd20'}]
    run_protection(window, 'guard-study', plan, through=1)
    folder = window/'guard-study'
    row = json.loads((folder/'progress.json').read_bytes())['rounds'][0]
    assert row['count'] == 1
    assert row['matched'] and 'timing_excess' in row
    assert 'buy' in row['accuracy'] and not (folder/'selection.json').exists()
    with pytest.raises(ValueError, match='训练记录不一致'):
        run_protection(window, 'guard-study', plan[::-1], through=1)
    with pytest.raises(ValueError, match='没有同时满足'):
        run_protection(window, 'guard-study', plan)
    assert not (folder/'result-report.json').exists()
    assert not (window/'published.json').exists()
