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
