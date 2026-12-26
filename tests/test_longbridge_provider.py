from datetime import date, datetime, timezone
import json

import pytest
import requests

from evoquant.domain import Market
from evoquant.providers.longbridge import LongbridgeProvider
from evoquant.routes.dependencies import _default_provider_factory


def test_longbridge_chunks_history_and_pairs_adjustments(monkeypatch):
    calls = []

    def post(_self, url, *, data, headers, timeout, allow_redirects):
        payload = json.loads(data)
        calls.append(payload)
        assert url == 'https://openapi.longbridge.com/v1/quote/history-candlesticks'
        assert not allow_redirects
        assert headers['Authorization'] == 'test-token'
        assert headers['X-Api-Signature'].startswith('HMAC-SHA256 SignedHeaders=')
        start = datetime.strptime(payload['date_request']['start_date'], '%Y%m%d')
        timestamp = str(int(start.replace(hour=5, tzinfo=timezone.utc).timestamp()))
        price = '20' if payload['adjust_type'] == 0 else '10'

        class Response:
            status_code = 200

            def raise_for_status(self):
                pass

            def json(self):
                conflicting = {
                    'timestamp': str(int(timestamp) + 2 * 86400), 'open': price,
                    'high': price, 'low': price, 'close': price, 'volume': '300',
                    'turnover': '6000',
                }
                return {'code': 0, 'data': {'symbol': 'BRK.B.US', 'candlesticks': [{
                    'timestamp': timestamp, 'open': price, 'high': price, 'low': price,
                    'close': price, 'volume': '300', 'turnover': '' if payload['adjust_type'] == 0 else '6000',
                }, {
                    'timestamp': str(int(timestamp) + 86400), 'open': '31.77',
                    'high': '33.50', 'low': '33.14', 'close': '33.14',
                    'volume': '300', 'turnover': '6000',
                }, conflicting, {**conflicting, 'volume': '301'}]}}

        return Response()

    monkeypatch.setattr('evoquant.providers.longbridge.requests.Session.post', post)
    monkeypatch.setattr('evoquant.providers.longbridge._wait_for_request_slot', lambda: None)
    rows = LongbridgeProvider('test-app', 'test-secret', 'test-token').sync_bars(
        ['BRK-B'], Market.US, date(2017, 1, 3), date(2020, 1, 3))
    assert [p['symbol'] for p in calls] == ['BRK.B.US'] * 4
    assert [(p['date_request'], p['adjust_type']) for p in calls] == [
        ({'start_date': '20170103', 'end_date': '20190929'}, 1),
        ({'start_date': '20170103', 'end_date': '20190929'}, 0),
        ({'start_date': '20190930', 'end_date': '20200103'}, 1),
        ({'start_date': '20190930', 'end_date': '20200103'}, 0),
    ]
    assert [bar.amount for bar in rows] == [6000, 6000]
    assert [(bar.symbol, bar.session, bar.close, bar.adjustment.factor) for bar in rows] == [
        ('BRK-B', date(2017, 1, 3), 10, 0.5), ('BRK-B', date(2019, 9, 30), 10, 0.5),
    ]


def _response(status, payload):
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(payload).encode()
    return response


def _daily(symbol):
    return _response(200, {'code': 0, 'data': {'symbol': symbol, 'candlesticks': [{
        'timestamp': int(datetime(2026, 10, 15, 14, tzinfo=timezone.utc).timestamp()),
        'open': '10', 'high': '12', 'low': '9', 'close': '11', 'volume': '50',
    }]}})


@pytest.mark.parametrize('status,code', [(400, 301607), (200, '301607')])
def test_longbridge_monthly_quota_only_skips_confirmed_rejections(monkeypatch, caplog, status, code):
    symbols = []
    clock = datetime(2026, 10, 15, tzinfo=timezone.utc)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.astimezone(tz)

    def quota(_self, url, *, data, **kwargs):
        symbol = json.loads(data)['symbol']
        symbols.append(symbol)
        if symbol == 'BRK.B.US' and clock.month == 10:
            return _response(status, {'code': code, 'message': 'secret-reply'})
        return _daily(symbol)

    monkeypatch.setattr('evoquant.providers.longbridge.datetime', Clock)
    monkeypatch.setattr('evoquant.providers.longbridge.requests.Session.post', quota)
    monkeypatch.setattr('evoquant.providers.longbridge._wait_for_request_slot', lambda: None)
    day = date(2026, 10, 15)
    provider = LongbridgeProvider('test-app', 'test-secret', 'test-token')
    # 冷启动时不知道哪些股票已占用了本月额度，后续仍需逐只尝试。
    rows = provider.sync_bars(['BRK-B', 'AAPL'], Market.US, day, day)
    assert [row.symbol for row in rows] == ['AAPL']
    assert set(provider.failures) == {'BRK-B'}
    assert '301607' in provider.failures['BRK-B'] and '月度' in provider.failures['BRK-B']
    assert 'secret-reply' not in str(provider.failures) + caplog.text
    rows = provider.sync_bars(['BRK-B', 'AAPL', 'MSFT'], Market.US, day, day)
    assert [row.symbol for row in rows] == ['AAPL', 'MSFT']
    assert set(provider.failures) == {'BRK-B'}
    assert symbols == ['BRK.B.US', 'AAPL.US', 'AAPL.US', 'AAPL.US', 'AAPL.US', 'MSFT.US', 'MSFT.US']
    # 月份按请求时间计算，历史回补的目标日期不影响额度刷新。
    clock = datetime(2026, 11, 2, tzinfo=timezone.utc)
    assert provider.sync_bars(['BRK-B'], Market.US, day, day)
    assert not provider.failures


@pytest.mark.parametrize('status,code,marker', [(400, 301606, '301606'), (200, '301606', '301606'),
                                                (429, None, 'HTTP 429')])
def test_longbridge_rate_limit_only_stops_current_batch(monkeypatch, caplog, status, code, marker):
    symbols = []

    def limited(_self, url, *, data, **kwargs):
        symbol = json.loads(data)['symbol']
        symbols.append(symbol)
        if len(symbols) == 1:
            return _response(status, {'code': code, 'message': 'secret-reply'})
        return _daily(symbol)

    monkeypatch.setattr('evoquant.providers.longbridge.requests.Session.post', limited)
    monkeypatch.setattr('evoquant.providers.longbridge._wait_for_request_slot', lambda: None)
    start = date(2026, 10, 15)
    provider = LongbridgeProvider('test-app', 'test-secret', 'test-token')
    assert not provider.sync_bars(['AAPL', 'MSFT'], Market.US, start, start)
    assert symbols == ['AAPL.US']
    assert set(provider.failures) == {'AAPL', 'MSFT'}
    assert all(marker in reason and '频率' in reason for reason in provider.failures.values())
    assert 'secret-reply' not in str(provider.failures) + caplog.text
    assert provider.sync_bars(['AAPL'], Market.US, start, start)
    assert not provider.failures


def test_longbridge_other_errors_never_leak_raw_response(monkeypatch, caplog):
    def post(_self, url, *, data, **kwargs):
        symbol = json.loads(data)['symbol']
        if symbol == 'AAPL.US':
            raise requests.Timeout('secret-timeout')
        if symbol == 'MSFT.US':
            return _response(400, {'code': 'secret-reply'})
        return _response(200, {'code': 301603})

    monkeypatch.setattr('evoquant.providers.longbridge.requests.Session.post', post)
    monkeypatch.setattr('evoquant.providers.longbridge._wait_for_request_slot', lambda: None)
    day = date(2026, 10, 15)
    provider = LongbridgeProvider('test-app', 'test-secret', 'test-token')
    assert not provider.sync_bars(['AAPL', 'MSFT', 'IBM'], Market.US, day, day)
    assert '超时' in provider.failures['AAPL']
    assert 'HTTP 400' in provider.failures['MSFT']
    assert '日线' in provider.failures['IBM']
    assert 'secret' not in str(provider.failures) + caplog.text


def test_factory_only_adds_longbridge_with_complete_credentials(monkeypatch):
    monkeypatch.setenv('LONGBRIDGE_APP_KEY', 'test-app')
    monkeypatch.setenv('LONGBRIDGE_APP_SECRET', 'test-secret')
    monkeypatch.delenv('LONGBRIDGE_ACCESS_TOKEN', raising=False)
    baseline = _default_provider_factory(Market.US).name
    monkeypatch.setenv('LONGBRIDGE_ACCESS_TOKEN', 'test-token')
    assert baseline == 'yfinance+tiingo'
    configured = _default_provider_factory(Market.US)
    assert configured.backup.name == 'longbridge'
    assert configured.name == 'yfinance+longbridge+tiingo'
    assert 'longbridge' not in _default_provider_factory(Market.CN).name
