import pytest


def test_etf_comparison_uses_equal_weight_equity_and_full_dates():
    from evoquant.services.timing_benchmarks import compare_etfs

    data = {'blocks': [{
        'phase': 'validation', 'start': '2025-01-02', 'end': '2025-01-03', 'sessions': 2,
        'symbols': {'A': {'equity': [100, 110, 100]}, 'B': {'equity': [100, 90, 120]}},
    }]}
    closes = {
        'SPY': {'2024-12-31': 100, '2025-01-02': 90, '2025-01-03': 110},
        'QQQ': {'2024-12-31': 100, '2025-01-03': 115},
    }
    result = compare_etfs(data, closes)['validation']
    assert result['strategy'] == pytest.approx({'net_return': .10, 'max_drawdown': 0})
    assert result['benchmarks'] == {'SPY': pytest.approx({'net_return': .10, 'max_drawdown': .10})}


def test_stock_comparison_uses_equal_symbols_and_only_available_sessions():
    from datetime import date
    from evoquant.services.timing_experiment import DailyBar
    from evoquant.services.timing_benchmarks import compare_stocks

    days = [date(2024, 1, i) for i in range(1, 7)]

    def bar(i, opening, close):
        return DailyBar(days[i], opening, max(opening, close), min(opening, close), close, 1000)

    bars = {
        'A': {days[0]: bar(0, 1, 1), days[2]: bar(2, 100, 110), days[4]: bar(4, 130, 150)},
        'B': {days[1]: bar(1, 10, 10), days[3]: bar(3, 9, 8), days[5]: bar(5, 2, 1)},
        'C': {days[1]: bar(1, 12, 12), days[4]: bar(4, 12, 12)},
        'D': {},
    }
    block = dict(session_dates=[day.isoformat() for day in days[1:5]], symbols={
        'A': dict(net_return=.4, points=[{'kind': 'fill'}] * 40),
        'B': dict(net_return=0, points=[]),
        'C': dict(net_return=0, points=[]),
        'D': dict(net_return=0, points=[]),
    })
    result = compare_stocks(block, bars)
    all_stocks = result['all']
    assert all_stocks['count'] == 3 and result['unavailable'] == 1
    assert all_stocks['outperformed'] == 1 and all_stocks['tied'] == 1
    assert all_stocks['beat_rate'] == pytest.approx(1/3)
    assert all_stocks['no_trade'] == 2 and all_stocks['idle_wins'] == 1
    assert all_stocks['mean_stock_return'] == pytest.approx(.1)
    assert all_stocks['mean_excess'] == pytest.approx((-.1+.2)/3)
    assert all_stocks['median_excess'] == 0
    assert result['up']['mean_excess'] == pytest.approx(-.1)
    assert result['down']['mean_excess'] == pytest.approx(.2)
    assert result['flat']['beat_rate'] == 0
    row = block['symbols']['A']['stock_comparison']
    assert (row['start'], row['end']) == ('2024-01-03', '2024-01-05')
    assert row['stock_return'] == pytest.approx(.5)
    assert row['excess'] == pytest.approx(-.1)
    assert block['symbols']['D']['stock_comparison'] is None


def test_stock_comparison_ties_and_empty_groups_do_not_create_wins():
    from datetime import date
    from evoquant.services.timing_experiment import DailyBar
    from evoquant.services.timing_benchmarks import compare_stocks

    day = date(2024, 1, 1)
    block = dict(session_dates=[day.isoformat()], symbols={'A': dict(net_return=.1, points=[{}])})
    result = compare_stocks(block, {'A': {day: DailyBar(day, 100, 110, 100, 110, 1000)}})
    assert result['all']['tied'] == 1 and result['all']['beat_rate'] == 0
    assert result['down']['count'] == 0 and result['down']['mean_excess'] is None
