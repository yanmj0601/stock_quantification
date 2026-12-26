"""质量快照仅描述实际输入，不推算策略通过率。"""
from datetime import date
from dataclasses import replace
from unittest.mock import patch

from evoquant.domain import Market
from evoquant.services.market_data import MarketBar


def bar(symbol='AAA', **changes):
    row = MarketBar(symbol, Market.US, date(2025, 1, 2), 10, 11, 9, 10, 100, 1000, True, False, False, False, 'fixture')
    return replace(row, **changes)


def test_quality_counts_requested_input_and_excludes_future_and_benchmark():
    from evoquant.services.data_quality import summarize_data_quality
    summary = summarize_data_quality([bar(), bar('SPY'), bar(session=date(2026, 1, 1))],
        universe={Market.US: ['AAA', 'BBB', 'AAA']}, as_of_date=date(2025, 1, 3), minimum_bars=2)
    assert summary['input_symbols'] == 2
    assert summary['observed_symbols'] == 1
    assert summary['missing_symbols'] == 1
    assert summary['insufficient_history_symbols'] == 1
    assert summary['bar_count'] == 1
    assert summary['end_date'] == '2025-01-02'
    assert summary['source_adjustment_distribution'] == [{'source': 'fixture', 'adjusted': True, 'bars': 1}]


def test_quality_anomalies_are_overlapping_and_exclusions_are_explicit():
    from evoquant.services.data_quality import summarize_data_quality
    summary = summarize_data_quality([bar(), bar(close=float('nan')), bar('BBB', source='other', adjusted=False)],
        universe={Market.US: ['AAA', 'BBB']}, excluded=[{'symbol': 'CCC', 'code': 'invalid_price'}])
    assert summary['invalid_price_symbols'] == 1
    assert summary['duplicate_session_symbols'] == 1
    assert summary['unadjusted_symbols'] == 1
    assert summary['excluded_symbols'] == 1
    assert summary['exclusion_summary'] == [{'code': 'invalid_price', 'count': 1}]
    assert summary['warnings']














def test_data_admission_counts_are_exclusive_across_markets():
    from evoquant.services.data_quality import summarize_data_admission
    result = summarize_data_admission({Market.US: ['AAA','BBB'], Market.CN: ['AAA','CCC']},
        {(Market.US,'AAA'): ('stale_data','insufficient_data'), (Market.CN,'AAA'): (),
         (Market.CN,'CCC'): ('needs_resync',)})
    assert result['data_eligible_symbols'] == 1
    assert result['data_excluded_symbols'] == 3
    assert sum(row['count'] for row in result['data_exclusion_summary']) == 3
    assert [row['code'] for row in result['data_exclusion_summary']] == ['no_input','insufficient_data','needs_resync']
