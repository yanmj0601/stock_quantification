from datetime import date, datetime, timedelta, timezone

from evoquant.domain import Market
from evoquant.services.kline_completeness import summarize_completeness, market_sessions


def test_thresholds_are_inclusive_cumulative_and_use_whole_universe():
    sessions = [date(2026, 1, 1) + timedelta(days=i) for i in range(100)]
    stocks = [{'symbol': s, 'listing_date': '2020-01-01', 'sessions': sessions[:n]}
              for s, n in [('A', 99), ('B', 95), ('C', 90), ('D', 89), ('EMPTY', 0)]]
    stocks.append({'symbol': 'UNKNOWN', 'listing_date': None, 'sessions': sessions})
    result = summarize_completeness(stocks, sessions)
    assert [t['symbols'] for t in result['thresholds']] == [1, 2, 3]
    assert [t['ratio'] for t in result['thresholds']] == [1/6, 2/6, .5]
    assert result['unknown_listing_symbols'] == 1
    assert result['assessed_symbols'] == 5


def test_new_listing_is_assessed_from_listing_and_off_calendar_bars_do_not_count():
    sessions = [date(2026, 1, d) for d in (5, 6, 7, 8, 9)]
    result = summarize_completeness([
        {'symbol': 'NEW', 'listing_date': '2026-01-08', 'sessions': [date(2026,1,8), date(2026,1,9)]},
        {'symbol': 'GAP', 'listing_date': '2020-01-01', 'sessions': [date(2026,1,4), *sessions[:-1]]},
        {'symbol': 'CONFLICT', 'listing_date': '2026-01-08', 'sessions': sessions},
        {'symbol': 'FUTURE', 'listing_date': '2027-01-01', 'sessions': []},
    ], sessions)
    assert [t['symbols'] for t in result['thresholds']] == [1, 1, 1]
    assert result['unknown_listing_symbols'] == 1
    assert result['not_yet_listed_symbols'] == 1
    assert result['assessed_symbols'] == 2


def test_empty_market_and_missing_calendar_do_not_claim_completeness():
    result = summarize_completeness([], [])
    assert result['assessed_symbols'] == 0
    assert all(t['ratio'] == 0 for t in result['thresholds'])
    assert result['calendar_available'] is False


def test_calendar_excludes_holidays_and_unclosed_sessions():
    now = datetime(2026, 10, 16, 18, tzinfo=timezone.utc)  # 纽约14点，尚未收盘
    us = market_sessions(Market.US, date(2026, 10, 12), now)
    assert us[-1] == date(2026, 10, 15)
    cn = market_sessions(Market.CN, date(2026, 10, 1), now)
    assert date(2026, 10, 1) not in cn
    assert cn[-1] == date(2026, 10, 16)
