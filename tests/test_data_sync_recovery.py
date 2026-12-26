"""行情降级要保留安全的诊断，不能把一只股票的额度错误扩大到整个市场。"""
from datetime import date
import json

import pytest
import requests

from evoquant.domain import Market
from evoquant.providers.longbridge import LongbridgeProvider
from evoquant.providers.tiingo import TiingoProvider
from evoquant.providers.yahoo import YahooFinanceProvider

DAY = date(2026, 12, 24)


def test_env_proxy_takes_precedence_over_development_proxy(monkeypatch):
    import platform
    from evoquant.routes.dependencies import _default_provider_factory
    from evoquant.services.data_sources import DataSourceSettings

    monkeypatch.setattr(DataSourceSettings, 'ensure_defaults', lambda self: None)
    monkeypatch.setattr(DataSourceSettings, 'get', lambda self, name: {'proxy': 'socks5h://host.docker.internal:1082'})
    monkeypatch.setenv('EVOQUANT_US_PROXY', 'http://proxy.example:8888')
    assert _default_provider_factory(Market.US, object()).primary.proxy == 'http://proxy.example:8888'
    monkeypatch.setenv('EVOQUANT_YAHOO_PROXY', 'http://quotes-only:7890')
    assert _default_provider_factory(Market.US, object()).primary.proxy == 'http://quotes-only:7890'
    assert _default_provider_factory(Market.CN, object()).backup.proxy == 'http://quotes-only:7890'
    monkeypatch.setenv('EVOQUANT_YAHOO_PROXY', '')
    assert _default_provider_factory(Market.US, object()).primary.proxy is None
    monkeypatch.delenv('EVOQUANT_YAHOO_PROXY')
    monkeypatch.setenv('EVOQUANT_US_PROXY', '')
    assert _default_provider_factory(Market.CN, object()).backup.proxy is None
    monkeypatch.delenv('EVOQUANT_US_PROXY')
    monkeypatch.setattr(platform, 'system', lambda: 'Linux')
    assert _default_provider_factory(Market.US, object()).primary.proxy == 'socks5h://host.docker.internal:1082'
    monkeypatch.setattr(platform, 'system', lambda: 'Darwin')
    assert _default_provider_factory(Market.US, object()).primary.proxy is None
    monkeypatch.setattr(DataSourceSettings, 'get', lambda self, name: {'proxy': 'http://proxy.example:8080'})
    assert _default_provider_factory(Market.US, object()).primary.proxy == 'http://proxy.example:8080'


@pytest.mark.parametrize(('status', 'body', 'expected'), [
    (403, b'Yahoo services no longer available in mainland China', '当前地区'),
    (403, b'forbidden', '访问被拒绝'),
    (429, b'too many requests', '频率受限'),
])
def test_direct_yahoo_rejection_is_visible_and_not_retried(monkeypatch, status, body, expected):
    import pandas as pd
    import yfinance
    from types import SimpleNamespace
    from curl_cffi.requests import Session

    calls = []

    def blocked(self, method, url, **kwargs):
        calls.append(1)
        return SimpleNamespace(status_code=status, content=body, url=url)

    def download(*, session, **kwargs):
        session.get('https://query1.finance.yahoo.com/v8/finance/chart/AAA', timeout=1)
        return pd.DataFrame()

    monkeypatch.delenv('EVOQUANT_US_PROXY', raising=False)
    monkeypatch.setattr(Session, 'request', blocked)
    monkeypatch.setattr(yfinance, 'download', download)
    provider = YahooFinanceProvider()
    for symbol in ('AAA', 'BBB'):
        assert provider.sync_bars([symbol], Market.US, DAY, DAY) == []
        assert expected in provider.failures[symbol]
        assert str(status) in provider.failures[symbol]
    assert len(calls) == 1


def test_bad_proxy_skips_duplicate_calls_and_does_not_leak_credentials(monkeypatch, caplog):
    import yfinance
    from curl_cffi.requests.exceptions import ProxyError
    calls = []

    def download(**kwargs):
        calls.append(kwargs['tickers'])
        raise ProxyError('proxy-private', code=5)

    monkeypatch.setattr(yfinance, 'download', download)
    provider = YahooFinanceProvider(proxy='socks5h://user:proxy-private@cache.invalid:1082')
    assert not provider.sync_bars(['AAA'], Market.US, DAY, DAY)
    assert not provider.sync_bars(['BBB'], Market.US, DAY, DAY)
    assert calls == ['AAA']
    assert provider.failures == {'BBB': 'Yahoo代理地址无法解析'}
    assert 'proxy-private' not in caplog.text


def test_tiingo_throttling_does_not_retry_every_symbol(monkeypatch, caplog):
    calls = []

    def limited(*args, **kwargs):
        calls.append(1)
        response = requests.Response()
        response.status_code = 429
        response.headers['Retry-After'] = '120'
        response._content = b'private-reply'
        return response

    monkeypatch.setattr(requests, 'get', limited)
    provider = TiingoProvider('test-cooldown-recovery-key', max_retries=0)
    assert not provider.sync_bars(['AAA', 'BBB'], Market.US, DAY, DAY)
    assert not provider.sync_bars(['CCC'], Market.US, DAY, DAY)
    assert len(calls) == 1
    assert provider.failures == {'CCC': 'Tiingo频率受限（HTTP 429）'}
    assert 'private-reply' not in caplog.text


def test_longbridge_rejections_are_shared_across_scheduled_jobs_by_account(monkeypatch):
    calls = []

    def quota(self, url, *, data, **kwargs):
        calls.append(json.loads(data)['symbol'])
        response = requests.Response()
        response.status_code = 400
        response._content = b'{"code":301607}'
        return response

    monkeypatch.setattr(requests.Session, 'post', quota)
    monkeypatch.setattr('evoquant.providers.longbridge._wait_for_request_slot', lambda: None)
    for name in ('LONGBRIDGE_APP_SECRET', 'LONGBRIDGE_ACCESS_TOKEN'):
        monkeypatch.setenv(name, 'test')
    for key in ('account-test-1', 'account-test-1', 'account-test-2'):
        monkeypatch.setenv('LONGBRIDGE_APP_KEY', key)
        provider = LongbridgeProvider.from_env()
        assert not provider.sync_bars(['TEMP'], Market.US, DAY, DAY)
        assert '301607' in provider.failures['TEMP']
    assert calls == ['TEMP.US', 'TEMP.US']


@pytest.mark.parametrize('code', [5, 7, 28])
def test_yahoo_recognizes_errors_absorbed_by_download(monkeypatch, code):
    import pandas as pd
    import yfinance
    from curl_cffi.requests import Session
    from curl_cffi.requests.exceptions import ConnectionError, ProxyError, Timeout

    calls = []

    def fail(self, method, url, **kwargs):
        calls.append(1)
        raise {5: ProxyError, 7: ConnectionError, 28: Timeout}[code]('private-proxy', code=code)

    def download(*, session, **kwargs):
        try:
            session.get('https://example.invalid', timeout=1)
        except Exception as exc:
            assert 'private-proxy' not in str(exc)
        return pd.DataFrame()

    monkeypatch.setattr(Session, 'request', fail)
    monkeypatch.setattr(yfinance, 'download', download)
    provider = YahooFinanceProvider(proxy='socks5h://proxy.invalid:1082')
    for symbol in ['AAA', 'BBB']:
        assert not provider.sync_bars([symbol], Market.US, DAY, DAY)
        assert '代理' in provider.failures[symbol]
    assert len(calls) == 1


def test_yahoo_direct_uses_own_session_after_proxy(monkeypatch):
    import pandas as pd
    import yfinance
    sessions = []
    monkeypatch.delenv('EVOQUANT_US_PROXY', raising=False)

    def download(**kwargs):
        sessions.append(kwargs.get('session'))
        return pd.DataFrame()

    monkeypatch.setattr(yfinance, 'download', download)
    for proxy in ['socks5h://old.invalid:1082', None]:
        YahooFinanceProvider(proxy=proxy).sync_bars(['AAA'], Market.US, DAY, DAY)
    assert sessions[1] is not None and sessions[1] is not sessions[0]
