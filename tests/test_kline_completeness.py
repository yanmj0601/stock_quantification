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


def test_cn_calendar_crosses_year_and_observes_close():
    from evoquant.services.kline_completeness import latest_completed_session

    for moment, expected in (
        ('2027-01-01T18:00:00+08:00', '2026-12-31'),
        ('2027-01-04T14:59:59+08:00', '2026-12-31'),
        ('2027-01-04T15:00:00+08:00', '2027-01-04'),
        ('2027-02-14T18:00:00+08:00', '2027-02-04'),
        ('2027-02-15T15:00:00+08:00', '2027-02-15'),
    ):
        assert latest_completed_session(Market.CN, datetime.fromisoformat(moment)) == date.fromisoformat(expected)


def test_cn_2027_exchange_closures_and_weekends():
    # 七个假期内的工作日均不交易，调休上班的周末也不开市。
    days = market_sessions(Market.CN, date(2027, 1, 1), datetime(2027, 12, 31, 8, tzinfo=timezone.utc))
    closed = {101, 205, 208, 209, 210, 211, 212, 405, 503, 504, 505,
              609, 915, 1001, 1004, 1005, 1006, 1007}
    assert len(days) == 261 - len(closed)
    assert all(d.weekday() < 5 and d.month * 100 + d.day not in closed for d in days)
    assert days[0] == date(2027, 1, 4)
    assert days[-1] == date(2027, 12, 31)


def test_cn_short_calendar_intervals():
    now = datetime(2027, 2, 11, 8, tzinfo=timezone.utc)
    assert market_sessions(Market.CN, date(2027, 2, 8), now) == []
    assert market_sessions(Market.CN, date(2027, 2, 12), now) == []
    now = datetime(2027, 1, 4, 7, tzinfo=timezone.utc)
    assert market_sessions(Market.CN, now.date(), now) == [now.date()]


def test_session_close_returns_utc_including_us_short_day():
    from evoquant.services.kline_completeness import session_close

    assert session_close(Market.CN, date(2027, 5, 8)) is None
    assert session_close(Market.CN, date(2027, 5, 6)) == datetime(2027, 5, 6, 7, tzinfo=timezone.utc)
    assert session_close(Market.US, date(2026, 11, 27)) == datetime(2026, 11, 27, 18, tzinfo=timezone.utc)


def test_shanghai_calendar_warns_before_expiry_and_never_guesses_later_sessions(caplog):
    import pytest
    from datetime import timedelta
    from evoquant.services.shanghai_calendar import ShanghaiCalendar, shanghai_schedule

    end = ShanghaiCalendar.bound_max().date()
    start = end - timedelta(days=60)
    shanghai_schedule(start, end - timedelta(days=46))
    assert '日历即将到期' not in caplog.text
    shanghai_schedule(start, end - timedelta(days=45))
    assert '日历即将到期' in caplog.text
    with pytest.raises(ValueError, match='请更新交易日历'):
        shanghai_schedule(start, end + timedelta(days=1))
