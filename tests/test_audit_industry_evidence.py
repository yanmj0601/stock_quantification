"""行业候选只在同一申报内核对每股估值，不能进入正式清单。"""
import pytest

from test_collect_universe_evidence import POSITIONED, TABLE, filing
from tools.audit_industry_evidence import audit_filing


def make_report(exhibit=TABLE, value='21340', currency='USD', date='December 31, 2024'):
    body = f'<p>Schedule of Investments (unaudited) {date}</p>' + exhibit
    data = filing(body)
    fields = f'<curCd>{currency}</curCd><valUSD>{value}</valUSD>'
    return data.replace(b'<units>NS', fields.encode() + b'<units>NS')


@pytest.mark.parametrize('exhibit', [TABLE, POSITIONED])
def test_corroborated_price_is_still_only_a_candidate(exhibit):
    raw = make_report(exhibit.replace('2,134', '2,222'))
    report = audit_filing(raw)
    row, = report['observations']
    assert row['grade'] == 'name_and_unit_value'
    assert row['amount_gap_usd'] == '0'
    assert row['industry_candidate'] == 'Aerospace & Defense'
    assert row['isin'] == 'US0000000000'
    assert report['known_on'] is None
    assert 'industry' not in row and 'members' not in report
    assert report['counts'] == {'name_and_unit_value': 1}


@pytest.mark.parametrize('amount, expected', [
    ('21340', 'shares_and_unit_value'), ('21340.5', 'shares_and_unit_value'),
    ('21339.5', 'shares_and_unit_value'), ('21339.49', 'outside_rounding'),
    ('0', 'unavailable'), ('-21340', 'unavailable'), ('NaN', 'unavailable'),
])
def test_no_tolerance_above_half_a_dollar(amount, expected):
    report = audit_filing(make_report(TABLE.replace('22,220', '$ 21,340'), amount))
    assert report['observations'][0]['grade'] == expected


def test_no_combining_ambiguous_dates_names_or_currencies():
    assert audit_filing(make_report(TABLE + TABLE))['counts'] == {'unmatched': 1}
    assert audit_filing(make_report(currency='EUR'))['counts'] == {'unavailable': 1}
    with pytest.raises(ValueError, match='日期'):
        audit_filing(make_report(date='December 31, 2025'))
