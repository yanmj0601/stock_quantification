"""模拟跟踪只使用决策前一交易日可知的 VIX 收盘，测试无公网请求。"""
from io import BytesIO

import pytest
import requests

from evoquant.providers import cboe_vix


DATES = ['2026-12-18', '2026-12-21', '2026-12-22', '2026-12-23']
HEADER = 'DATE,OPEN,HIGH,LOW,CLOSE\n'
DATA = HEADER + (
    '12/18/2026,21,22,17,17.390000\n'
    '12/21/2026,18,19,16,17.000000\n'
    '12/22/2026,18,19,16,17.350000\n'
)


@pytest.fixture
def frozen(tmp_path, monkeypatch):
    def offline(*args, **kwargs):
        pytest.fail('不应请求外部数据')

    monkeypatch.setattr(requests, 'get', offline)
    (tmp_path / 'inputs').mkdir()
    (tmp_path / 'inputs' / 'vix-research.csv').write_text('session,close\n2026-12-18,17.39\n')
    return tmp_path


def respond(monkeypatch, payload, status=200):
    calls = []

    def fetch(url, **kwargs):
        calls.append((url, kwargs))
        result = requests.Response()
        result.status_code = status
        result.raw = BytesIO(payload)
        return result

    monkeypatch.setattr(requests, 'get', fetch)
    return calls


def test_first_increment_only_needs_the_frozen_close(frozen):
    assert cboe_vix.load_increment(frozen, DATES[:1]) == {}
    assert cboe_vix.load_increment(frozen, DATES[:2]) == {DATES[0]: 17.39}


def test_downloads_once_and_ignores_current_and_later_closes(frozen, monkeypatch):
    text = DATA + '12/23/2026,1,1,1,INVALID\n12/24/2026,1,1,1,50\n'
    calls = respond(monkeypatch, text.encode('utf-8-sig'))
    assert cboe_vix.load_increment(frozen, DATES) == dict(zip(DATES[:-1], [17.39, 17., 17.35]))
    assert len(calls) == 1
    url, options = calls[0]
    assert url == 'https://cdn-api.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv'
    assert options['timeout'] and options['stream'] and not options['allow_redirects']


@pytest.mark.parametrize('dates', [[], DATES[1:3], DATES[:2]*2, DATES[::-1], ['2026-12-18', '2026-13-31']])
def test_requires_frozen_anchor_and_ordered_dates(frozen, dates):
    with pytest.raises(ValueError, match='VIX'):
        cboe_vix.load_increment(frozen, dates)


@pytest.mark.parametrize('payload', [
    DATA.replace('17.390000', '18.4'),
    DATA.replace('12/18/2026', '12/17/2026'),
    DATA.replace('12/21/2026', '12/20/2026'),
    DATA + '12/21/2026,18,19,16,17\n',
    DATA.replace('17.350000', 'NaN'),
    DATA.replace('17.350000', 'Inf'),
    DATA.replace('17.350000', '0'),
    DATA.replace('17.350000', '-1'),
    DATA.replace('17.350000', 'bad'),
    DATA.replace('CLOSE', 'OTHER'),
])
def test_rejects_revisions_missing_dates_duplicates_and_invalid_closes(frozen, monkeypatch, payload):
    respond(monkeypatch, payload.encode())
    with pytest.raises(ValueError, match='VIX'):
        cboe_vix.load_increment(frozen, DATES)


def test_response_is_bounded_and_failures_do_not_expose_remote_details(frozen, monkeypatch):
    def timeout(*args, **kwargs):
        raise requests.Timeout('PRIVATE')

    monkeypatch.setattr(requests, 'get', timeout)
    with pytest.raises(RuntimeError, match='VIX') as error:
        cboe_vix.load_increment(frozen, DATES)
    assert 'PRIVATE' not in str(error.value) and error.value.__suppress_context__
    for payload, status in [(b'PRIVATE', 403), (DATA.encode(), 302), (b' ' * (2**21 + 1), 200)]:
        respond(monkeypatch, payload, status)
        with pytest.raises(RuntimeError, match='VIX') as error:
            cboe_vix.load_increment(frozen, DATES)
        assert 'PRIVATE' not in str(error.value)
