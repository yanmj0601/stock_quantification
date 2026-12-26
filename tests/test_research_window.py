import csv

import pytest

from tools.freeze_us_window import export_prices, vix_window


def test_partial_window_keeps_history_and_skips_bad_bars(tmp_path):
    days = ['2020-01-02', '2020-01-03', '2020-01-06', '2020-01-07']
    rows = [('A', days[1], 10, 11, 9, 10, 100, 'a'),
            ('A', days[2], 11, 10, 9, 10, 100, 'a'),
            ('A', days[3], 10, 11, 9, 10, 100, 'b'),
            ('B', days[0], 20, 20, 19, 19, 120, 'c'),
            ('B', days[1], 20, 20, 19, 19, 120, 'c')]
    file = tmp_path/'window.csv'
    coverage = export_prices(rows, days, file)
    assert coverage['A']['first'] == days[1]
    assert coverage['A']['last'] == days[3]
    assert coverage['A']['missing_inside'] == 1
    assert coverage['A']['sources'] == ['a', 'b']
    assert coverage['B']['last'] == days[1]
    with file.open() as stream:
        assert [(r['symbol'], r['session']) for r in csv.DictReader(stream)] == [
            ('A',days[1]), ('A',days[3]), ('B',days[0]), ('B',days[1])]


def test_window_rejects_duplicates_and_missing_vix(tmp_path):
    row = ('A', '2019-01-01', 10, 11, 9, 10, 100, 'one')
    with pytest.raises(ValueError):
        export_prices([row, row], [row[1]], tmp_path/'prices.csv')
    vix = tmp_path/'vix.csv'
    vix.write_text('DATE,CLOSE\n12/31/2018,15\n')
    assert vix_window(vix, ['2018-12-31']) == {'2018-12-31':15}
    with pytest.raises(ValueError):
        vix_window(vix, ['2018-12-30'])


def test_gap_breaks_history_but_preserves_position_and_benchmark():
    from datetime import date, timedelta
    from evoquant.services.timing_experiment import DailyBar, replay_block
    from evoquant.services.timing_benchmarks import compare_stocks
    days = [date(2023, 1, 1) + timedelta(days=i) for i in range(7)]
    bars = {'A': {d: DailyBar(d, p, p, p, p, 10.) for d, p in zip(days, [10,11,12,0,100,110,120]) if p}}
    lengths = []

    def buy(ctx):
        lengths.append(len(ctx.history['A']))
        return {'A': 1.}

    block = replay_block(days, bars, buy, split_gaps=True, fee_rate=0.)
    result = block['symbols']['A']
    assert lengths == [1, 2, 3, 1, 2]
    assert result['cancelled_orders'] == 1
    assert [p['session'] for p in result['points'] if p['forced']] == [days[-1].isoformat()]
    assert result['net_return'] == pytest.approx(120/11 - 1)
    assert compare_stocks(block, bars)['all']['mean_stock_return'] == pytest.approx(11.)


def test_segmented_features_and_account_paths():
    from datetime import date, timedelta
    import numpy as np
    from evoquant.research.evaluation import reconcile, simulate, candles_for, evaluate
    from evoquant.research.registry import prepare_inputs, build_strategy
    from evoquant.research.robot import Rules
    from evoquant.research.regimes import RegimeRules
    from evoquant.research.patterns import PatternRules
    from evoquant.services.timing_experiment import DailyBar, replay_block
    from evoquant.research.segments import market_for_segments
    days = [date(2025, 1, 1) + timedelta(days=i) for i in range(180)]
    bars = {'A': {d: DailyBar(d, p, p+.1, p-.1, p, 1000.) for i, d in enumerate(days)
                  if i != 85 for p in [100 + i + 500 * (i>85)]}}
    vix = {days[0]-timedelta(days=1): 12., **dict.fromkeys(days, 15.)}
    market = market_for_segments(days, bars, vix)
    assert market['count'][84] == 1 and market['count'][86] == 0
    configs = [Rules(), RegimeRules(), PatternRules('consensus', RegimeRules())]
    x = prepare_inputs(days, bars, market, configs)
    assert np.isnan(x['signals']['atr'][86, 0])
    assert not x['signals']['state'][86:106].any()
    assert not x['detectors']['consensus'][86:106].any()
    for cfg in configs:
        block = replay_block(days, bars, build_strategy(x, cfg).decide, split_gaps=True)
        eq, marks = simulate(x, cfg, .001, 100000.)
        reconcile(block, eq, marks)
        metrics = evaluate(eq, marks, candles_for(days, bars), x['spans'])
        assert metrics['mean_stock_return'] == pytest.approx(779/100 - 1)
        assert eq[86, 0] == eq[87, 0]


def test_signal_outcome_does_not_bridge_missing_bars():
    import numpy as np
    from tools.diagnose_patterns import direction_spread
    x = dict(symbols=['A'], spans=[[(0, 28), (30, 60)]], close=np.arange(60.)[:,None],
             signals={'model': np.zeros((60, 1))})
    x['signals']['model'][22:28, 0] = 1
    assert direction_spread(x, 'model')['up'] is None


def test_window_keeps_full_and_partial_histories_together(tmp_path):
    days = ['2020-01-02', '2020-01-03', '2020-01-06']
    rows = [(symbol, day, 10, 11, 9, 10, 100, source)
            for symbol, sources in [('A', ['a', 'a', 'a']), ('B', ['a', 'b', 'b']), ('C', ['a'])]
            for day, source in zip(days, sources)]
    coverage = export_prices(rows, days, tmp_path/'prices.csv')
    assert {s: row['sessions'] for s, row in coverage.items()} == {'A': 3, 'B': 3, 'C': 1}


def test_etf_fetch_requires_adjusted_complete_series(monkeypatch):
    from datetime import date
    from types import SimpleNamespace
    from evoquant.providers.yahoo import YahooFinanceProvider
    from tools.freeze_us_window import fetch_benchmarks
    days = ['2020-01-02', '2020-01-03']
    bars = [SimpleNamespace(symbol=symbol, session=date.fromisoformat(day), close=120., adjusted=True)
            for symbol in ('SPY', 'QQQ') for day in days]
    monkeypatch.setattr(YahooFinanceProvider, 'sync_bars', lambda *args: bars)
    assert fetch_benchmarks(days)['QQQ'] == dict.fromkeys(days, 120.)
    bars[-1].adjusted = False
    with pytest.raises(ValueError, match='QQQ'):
        fetch_benchmarks(days)
