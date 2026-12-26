"""交易结束后的独立账户复盘，不调用模型或服务。"""
from dataclasses import replace

import pandas as pd
import pytest

from evoquant.lab.artifacts import archive
from evoquant.lab.control import Journal
from evoquant.lab.data import Panel
from evoquant.lab.timing import diagnostics, simulate
from evoquant.research.inputs import save
from tools import audit_timing_reentry as diagnostic
from tools.audit_timing_reentry import analyze


def replay(changes, prices=None, stop=None):
    dates = pd.date_range('2020-01-01', periods=36).strftime('%Y-%m-%d')
    bars = pd.DataFrame({'ABC': 10.}, index=dates)
    for i, price in (prices or {}).items():
        bars.iloc[i, 0] = price
    series = bars['ABC']
    panel = Panel(bars, bars, bars, bars, bars, series, series, series)
    orders = bars * float('nan')
    for i, weight in changes.items():
        orders.iloc[i-1, 0] = weight
    result = simulate(panel, orders, .0015, stop=stop)
    return panel, result


def test_missed_exit_can_recover_before_day_five_and_avoids_higher_cost():
    p, sim = replay({1: 1., 2: 0., 3: .5, 4: 1.}, {3: 9., 6: 11.})
    report = analyze(p, sim.fills, sim.equity, sim.rate)
    exits = report['exit']
    assert exits['missed_count'] == exits['eligible'] == 1
    assert exits['missed_rebuy']['next_day'] == 1
    assert exits['missed_rebuy']['median_price_change'] == pytest.approx(-.1)
    assert exits['missed_rebuy']['mean_cost'] == pytest.approx(.9 * 1.0015 - .9985)
    assert exits['missed_rebuy']['median_share_coverage'] == pytest.approx(.5 * .9985 / .9 / 1.00075)
    assert exits['missed_rebuy']['full_recoveries'] == 0
    assert exits['missed_mean_shortfall_5'] == pytest.approx((1.1 / 1.0015 - sim.equity[6, 0]) * 1.0015)
    assert exits['missed_mean_shortfall_5'] < 0
    assert report['fees']['加仓'] > 0


def test_full_exits_and_small_trim_reversals_have_distinct_bases():
    p, sim = replay({1: 1., 2: .75, 3: .5, 4: .75, 6: 0.}, {7: 11., 10: 12.})
    report = analyze(p, sim.fills, sim.equity, sim.rate)
    assert report['reduce']['eligible'] == 2
    assert report['reduce']['rebuy']['count'] == 1
    assert report['reduce']['rebuy']['next_day'] == 1
    assert report['exit']['rebuy']['count'] == 0
    assert report['exit']['rebuy']['mean_cost'] is None
    assert report['all_sales']['missed_count'] == 2
    assert report['all_sales']['missed_rate'] == pytest.approx(2 / 3)
    assert report['all_sales']['weighted_missed_rate'] == pytest.approx((.25 + .75) / 1.25, abs=.002)
    assert sum(report['fees'].values()) == pytest.approx(sim.cost)


def test_no_future_labels_across_halt_fold_or_last_day():
    p, sim = replay({1: 1., 2: .5, 5: 1., 10: 0., 12: 1., 35: 0.}, {3: None})
    audit = analyze(p, sim.fills, sim.equity, sim.rate)
    assert audit['all_sales']['count'] == 3
    assert audit['all_sales']['eligible'] == 0
    assert audit['all_sales']['missed_rate'] is None
    assert audit['all_sales']['rebuy']['count'] == 0
    assert audit['all_sales']['rebuy']['interrupted'] == 2


def test_abnormal_jump_only_affects_sensitivity_not_reported_raw_counts():
    prices = {2: 8., 3: 8., **dict.fromkeys(range(4, 36), 80.)}
    p, sim = replay({1: 1., 3: 1., 4: 1.}, prices, stop=.18)
    result = analyze(p, sim.fills, sim.equity, sim.rate)
    assert result['stop']['eligible'] == result['stop']['missed_count'] == 1
    assert result['stop']['rebuy']['mean_cost'] == pytest.approx(10 * 1.0015 - .9985)
    assert result['stop']['rebuy']['jump_pairs'] == 1
    assert result['stop']['rebuy']['mean_cost_without_jumps'] is None
    assert result['stop']['rebuy']['largest_jump_pair']['symbol'] == 'ABC'
    assert result['other_exit']['eligible'] == 0


def test_misaligned_or_modified_fills_fail_closed():
    p, sim = replay({1: 1., 4: 0.})
    bad = replace(p, open=p.open * 2)
    with pytest.raises(ValueError, match='成交'):
        analyze(bad, sim.fills, sim.equity, sim.rate)
    with pytest.raises(ValueError, match='账户'):
        analyze(p, sim.fills, sim.equity[:, :0], sim.rate)
    sim.fills[0][1]['action'] = '减仓'
    with pytest.raises(ValueError, match='成交'):
        analyze(p, sim.fills, sim.equity, sim.rate)


def test_rebuy_after_fifth_close_is_not_counted_as_early_coverage():
    p, sim = replay({1: 1., 2: .5, 7: 1.}, {6: 11., 7: 9.})
    pairs = analyze(p, sim.fills, sim.equity, sim.rate)['reduce']['missed_rebuy']
    assert pairs['median_days'] == 5
    assert pairs['by_fifth_close'] == 0
    assert pairs['full_recoveries'] == 1
    assert pairs['median_share_coverage'] == 1.


def test_audit_requires_training_snapshot_and_unmodified_stock_archive(tmp_path, monkeypatch):
    p, sim = replay({1: 1., 2: 0., 3: .5}, {6: 11.})
    log = Journal(tmp_path)
    folder = log.folder('trial')
    report = diagnostics(p, sim)
    report.update(version='v1', engine='engine', snapshot='train', baseline=report['metrics'])
    artifact = archive(folder / 'v1', report, p, sim)
    state = dict(track='timing', protocol='engine', snapshot='train',
                 rounds=[dict(version='v1', artifact=artifact)])
    save(folder / 'state.json', state)
    monkeypatch.setattr(diagnostic, 'snapshot', lambda root: 'different')
    with pytest.raises(ValueError, match='冻结行情'):
        diagnostic.audit(log, 'trial', 'v1', tmp_path)
    monkeypatch.setattr(diagnostic, 'snapshot', lambda root: 'train')
    monkeypatch.setattr(diagnostic, 'load', lambda root: p)
    monkeypatch.setattr(diagnostic, '_baseline', lambda root, panel: analyze(panel, sim.fills, sim.equity, sim.rate))
    result = diagnostic.audit(log, 'trial', 'v1', tmp_path)
    assert result['candidate']['exit']['missed_rate'] == 1
    (folder / 'v1' / 'stocks.zip').write_bytes(b'broken')
    with pytest.raises(ValueError, match='归档摘要'):
        diagnostic.audit(log, 'trial', 'v1', tmp_path)
