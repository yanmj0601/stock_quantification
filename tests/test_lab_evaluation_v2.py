"""用已知现金和股数的微型账户检查离线评价。"""
import json

import numpy as np
import pandas as pd
import pytest

from evoquant.lab.data import Panel
from evoquant.lab.evaluation_v2.measures import Market, analyze
from evoquant.lab.evaluation_v2.rules import RULES, judge, score
from evoquant.lab.timing import simulate


def market(gap=None, jump=1.10):
    days = pd.date_range("2020-01-01", periods=360).strftime("%Y-%m-%d")
    close = pd.DataFrame({"X": np.r_[np.arange(1., 101.), np.full(260, 100. * jump)]}, index=days)
    if gap is not None:
        close.iloc[gap] = np.nan
    opening = close.shift(fill_value=1).where(close.notna()).fillna(close)
    spy = close.X.ffill()
    return Panel(opening, close, opening, close, close, spy, spy, spy)


def trade(p, changes, fee=0.):
    targets = p.close * np.nan
    for i, weight in changes.items():
        targets.iloc[i - 1] = weight
    return simulate(p, targets, fee)


def test_masks_are_lagged_require_continuity_and_stop_at_folds():
    m = Market(market(160))
    assert not m.trend[79, 0] and m.trend[80, 0]
    assert m.trend[100, 0] == Market(market(jump=.4)).trend[100, 0]
    assert m.good[20][100, 0] and not m.good[20][101, 0]
    assert not m.good[5][156, 0] and not m.good[5][240, 0] and m.good[5][241, 0]


def test_partial_sale_followed_by_reentry_is_one_window_with_real_cost():
    p = market()
    r = trade(p, {80: 1., 100: .5, 101: 0., 102: 1.})
    stats = analyze(Market(p), r, r)
    sell = stats['sales']['20']['trend']
    assert sell['count'] == 1 and sell['restored'] == 1
    assert sell['lost_bp'] * sell['days'] == pytest.approx(500)
    assert sell['net_bp'] == pytest.approx(sell['lost_bp'])
    assert stats['actions']['20']['reduce']['contribution_bp'] < 0
    assert stats['actions']['20']['exit']['count'] == 0
    fee = trade(p, {80: 1., 100: .5, 101: 0., 102: 1.}, .0015)
    costly = analyze(Market(p), fee, fee)['sales']['20']['trend']
    assert costly['net_bp'] > sell['net_bp']


def test_drop_is_saved_and_no_sell_is_not_a_missing_market():
    p = market(jump=.9)
    r = trade(p, {81: 1., 100: 0.})
    s = analyze(Market(p), r, r)['sales']['20']['trend']
    assert s['net_bp'] * s['days'] == pytest.approx(-1000)
    assert s['lost_bp'] == 0 and s['saved_bp'] > 0
    held = trade(p, {81: 1.})
    assert analyze(Market(p), held, held)['metrics']['trend_net_20'] == 0
    no_trend = market()
    for a in (no_trend.close, no_trend.open):
        a[:] = 100
    cash = trade(no_trend, {})
    assert analyze(Market(no_trend), cash, cash)['metrics']['trend_net_20'] is None


def test_rally_uses_opening_weight_not_closing_weight():
    p = market()
    r = trade(p, {100: .5})
    result = analyze(Market(p), r, r)
    assert result['trend']['main']['capture'] == pytest.approx(.05 / (sum(1/i for i in range(80, 100))+.1))
    assert result['buys']['20']['count'] == 1
    assert result['buys']['20']['edge'] == pytest.approx(.1)
    json.dumps(result, allow_nan=False)


def fixture_metrics():
    return {**{k: 0.1 for group in RULES.values() for k in group['scales']},
            'annual': .07, 'max_drawdown': .23, 'median_dd': .57, 'trend_capture': .98,
            'trend_net_20': .01, 'turnover': 36., 'stock_wins': 0, 'stocks': 100,
            'relative_wins': 0, 'entries': 30, 'exits': 30, 'active_days': 30, 'exposure': .2}


def test_gates_boundaries_ignore_price_label_and_scores_never_override_blocks():
    base = fixture_metrics()
    ok = dict(base, annual=base['annual']+.002, trend_capture=.97, turnover=54.,
              relative_wins=2, stock_wins=51, missed_rate=1.)
    assert judge(ok, base)['passed']
    for key, bad in [('stock_wins', 50), ('relative_wins', 1), ('turnover', 54.1),
                     ('trend_capture', .969), ('trend_net_20', .011), ('median_dd', .58),
                     ('max_drawdown', .24), ('annual', .071), ('entries', 0),
                     ('trend_net_20', None), ('trend_capture', float('nan'))]:
        assert not judge(dict(ok, **{key: bad}), base)['passed'], key
    assert not judge(ok, base, research_only=True)['qualified']


def test_six_fixed_scales_and_absent_evidence():
    base = fixture_metrics()
    s = score(base, base)
    assert len(s['dimensions']) == 6 and s['total'] == pytest.approx(50)
    assert [g['weight'] for g in RULES.values()] == [15, 25, 20, 15, 15, 10]
    assert score(dict(base, trend_net_20=1), base)['total'] < 50
    assert score(dict(base, trend_net_20=None), base)['total'] is None


def frozen_round(tmp_path):
    from evoquant.lab.artifacts import archive
    from evoquant.lab.control import Journal
    from evoquant.lab.runner import FEE
    from evoquant.lab.timing import diagnostics

    p = market()
    r = trade(p, {80: 1., 100: .5, 101: 0.}, FEE)
    report = diagnostics(p, r)
    report.update(version='v1', snapshot='prices', engine='earlier', baseline=report['metrics'])
    store = Journal(tmp_path)
    folder = store.folder('study') / 'v1'
    artifact = archive(folder, report, p, r)
    row = dict(version='v1', metrics=report['metrics'], baseline=report['baseline'], artifact=artifact)
    state = dict(id='study', protocol='earlier', snapshot='prices', rounds=[row])
    (folder.parent / 'state.json').write_text(json.dumps(state))
    return p, r, store, folder, state, row


def test_verification_reconstructs_from_fills_and_refuses_tampering(tmp_path):
    from evoquant.lab.evaluation_v2.batch import verified_report, reconstruct

    p, r, log, folder, s, row = frozen_round(tmp_path)
    d = verified_report(log, s, row, 'prices')
    got = reconstruct(p, folder, d)
    np.testing.assert_array_equal(got.equity, r.equity)
    with pytest.raises(ValueError, match='快照'):
        verified_report(log, s, row, 'other')
    with pytest.raises(ValueError, match='收盘'):
        reconstruct(market(jump=.88), folder, d)
    with pytest.raises(ValueError, match='股票'):
        reconstruct(p, folder, dict(d, symbols=['Y']))
    with (folder / 'stocks.zip').open('ab') as fp:
        fp.write(b'!')
    with pytest.raises(ValueError, match='校验'):
        reconstruct(p, folder, d)


def test_ranking_is_strict_distinct_and_keeps_diagnostics():
    from evoquant.lab.evaluation_v2.batch import rank

    def example(ident, value, valid, path):
        return dict(id=ident, version=ident, track='timing', total=value, qualified=valid,
                    dimensions={'风险控制': 50}, path_digest=path)

    rows = [example('bad', 99, False, 'unique'), example('good', 75, True, 'a'),
            example('second', 60, True, 'b'), example('copy', 75, True, 'a')]
    rank(rows)
    assert [r['rank'] for r in rows] == [None, 1, 2, None]
    assert rows[3]['same_as'] == 'good'
    only_bad = [example('blocked', 96, False, 'b')]
    rank(only_bad)
    assert only_bad[0]['rank'] is None


def test_no_exit_samples_remain_distinct_from_zero_missed_events():
    from evoquant.lab.evaluation_v2.batch import _profile
    from evoquant.lab.timing import diagnostics

    p = market()
    r = trade(p, {80: 1.})
    result = _profile(Market(p), r, r, diagnostics(p, r), dict(zero=0., double=0.))
    json.dumps(result, allow_nan=False)
    assert result['metrics']['price_sample'] == 0
    assert result['metrics']['price_missed'] is None


def test_completed_trends_ignore_censored_runs_and_charge_late_entry():
    p = market()
    p.close.iloc[80:100] = 41.
    p.open.iloc[80:100] = 41.
    p.close.iloc[100:109] = 150.
    p.close.iloc[109:] = 1.
    m = Market(p)
    held = trade(p, {103: 1.})
    result = analyze(m, held, held)['episodes']
    assert result == dict(count=1, missed=0, miss_rate=0., delay=2., on_start=0.)
    missed = analyze(m, trade(p, {}), held)['episodes']
    assert missed['miss_rate'] == 1 and missed['delay'] is None


def test_summary_export_handles_both_tracks_without_assigning_portfolio_points(tmp_path):
    import csv
    from tools.evaluate_studies_v2 import write_results

    base = dict(metrics=fixture_metrics(), **score(fixture_metrics(), fixture_metrics()))
    a = dict(base, id='test/R1', version='abcdef', track='timing', qualified=True,
             rank=1, reasons=[], old_qualified=False)
    b = dict(id='portfolio/R1', version='22222222222222222222', track='portfolio',
             metrics={'annual': .1}, rank=None, qualified=False, reasons=['缺资料'], old_qualified=False)
    data = dict(baseline=base, candidates=[a, b])
    folder = write_results(tmp_path, data)
    assert folder == write_results(tmp_path, data)
    rows = list(csv.DictReader((folder/'评价明细.csv').open(encoding='utf-8-sig')))
    assert [x['版本'] for x in rows] == ['States 87', 'test/R1', 'portfolio/R1']
    assert rows[2]['综合分'] == '' and rows[2]['未通过原因'] == '缺资料'
    assert json.loads((folder/'profiles.json').read_bytes()) == data


def test_sensitivity_separates_adjacent_nontrend_and_trend_sales():
    p = market()
    p.close.iloc[80:95] = 41.
    p.open.iloc[80:95] = 41.
    p.close.iloc[95:109] = 150.
    p.close.iloc[109:] = 1.
    r = trade(p, {80: 1., 94: .7, 97: .5, 98: .3})
    result = analyze(Market(p), r, r)['sales']['20']
    assert result['trend']['count'] == 0
    assert result['trend_first']['raw'] == 2
    assert result['trend_first']['count'] == 1
    assert result['trend_first']['net_bp'] < 0


def test_small_batch_is_serializable_and_never_edits_a_study(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from evoquant.lab.evaluation_v2 import batch
    from evoquant.lab.runner import FEE
    from evoquant.lab.timing import diagnostics
    from evoquant.lab.artifacts import archive

    p, r, store, folder, s, row = frozen_round(tmp_path)
    report = diagnostics(p, r)
    report.update(version='v2', snapshot='prices', engine='earlier', stress=dict(zero=0., double=0.),
                  baseline=report['metrics'])
    artifact = archive(folder.parent/'v2', report, p, r)
    row.update(version='v2', artifact=artifact, hypothesis='不更改课题', qualified=False, reasons=['样本不足'])
    s.update(track='timing', title='测试', objective='复核', status='locked', budget=1, used=1,
             selected='v2', updated_at='2026-01-01', max_drawdown=.3, min_improvement=.002)
    state_path = folder.parent/'state.json'
    state_path.write_text(json.dumps(s))
    frozen = state_path.read_bytes()
    monkeypatch.setattr(batch, 'snapshot', lambda *_: 'prices')
    engine = SimpleNamespace(identity='prices', root=tmp_path, panel=p, history=None, signals=r.signals)
    result = batch.evaluate(engine, store)
    assert not result['candidates'][0]['qualified'] and result['candidates'][0]['selected']
    assert result['fee'] == FEE
    assert state_path.read_bytes() == frozen
    json.dumps(result, allow_nan=False)


def test_v2_ticket_can_tighten_but_never_weaken_hard_gates():
    base = fixture_metrics()
    ok = dict(base, annual=.073, max_drawdown=.22, relative_wins=2, stock_wins=51)
    assert judge(ok, base)['qualified']
    assert not judge(ok, base, max_drawdown=.21)['qualified']
    assert not judge(ok, base, min_improvement=.004)['qualified']
    assert not judge(dict(ok, annual=.071), base, min_improvement=0.)['qualified']
    assert not judge(dict(ok, max_drawdown=.25), base, max_drawdown=.30)['qualified']
