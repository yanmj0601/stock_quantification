"""只在同一授权范围内复用行情请求的限额记录。"""
from datetime import date
from email.utils import formatdate
from types import SimpleNamespace

import pytest
import requests

from evoquant.domain import Market
from evoquant.providers.longbridge import LongbridgeProvider
from evoquant.providers.tiingo import TiingoProvider
from evoquant.providers.failover import FailoverProvider

DAY = date(2026, 12, 24)


def test_tiingo_monthly_limit_can_arrive_as_http_success(monkeypatch, caplog):
    class Empty:
        name = 'yfinance'

        def sync_bars(self, *args):
            return []

    calls = []

    def get(url, **kwargs):
        ticker = url.split('/')[-2]
        calls.append(ticker)
        response = requests.Response()
        response.status_code = 200
        response._content = (
            b'{"detail":"Monthly symbol limit reached. Upgrade secret-test-string"}'
            if ticker == 'new' else
            b'[{"date":"2026-12-24","open":2,"high":2,"low":2,"close":2,"volume":10}]'
        )
        return response

    monkeypatch.setattr(requests, 'get', get)
    for key in ('tiingo-month-test', 'tiingo-month-test', 'tiingo-other-test'):
        provider = FailoverProvider(Empty(), TiingoProvider(key))
        bars = provider.sync_bars(['NEW', 'OLD'], Market.US, DAY, DAY)
        assert [b.symbol for b in bars] == ['OLD']
        assert 'Tiingo月度标的额度已满' in provider.failures['NEW']
        assert 'secret-test-string' not in str(provider.failures) + caplog.text
    assert calls == ['new', 'old', 'old', 'new', 'old']


@pytest.mark.parametrize('header', ['120', formatdate(1_800_000_120, usegmt=True)])
def test_tiingo_cooldown_survives_new_jobs_and_expires_per_key(monkeypatch, header):
    elapsed = 0
    clock = SimpleNamespace(time=lambda: 1_800_000_000 + elapsed, monotonic=lambda: 900 + elapsed)
    monkeypatch.setattr('evoquant.providers.tiingo.time', clock)
    calls = []
    sleeps = []

    def get(url, **kwargs):
        calls.append(url.split('/')[-2])
        response = requests.Response()
        if len(calls) == 1:
            response.status_code = 429
            response.headers['Retry-After'] = header
        else:
            response.status_code = 200
            response._content = b'[]'
        return response

    monkeypatch.setattr(requests, 'get', get)
    key = 'limited-' + header
    first = TiingoProvider(key, sleep=sleeps.append)
    first.sync_bars(['AAA'], Market.US, DAY, DAY)
    assert not sleeps and calls == ['aaa']
    elapsed = 100
    second = TiingoProvider(key)
    second.sync_bars(['BBB'], Market.US, DAY, DAY)
    assert '429' in second.failures['BBB']
    TiingoProvider('other-account').sync_bars(['CCC'], Market.US, DAY, DAY)
    assert calls == ['aaa', 'ccc']
    elapsed = 120
    second.sync_bars(['DDD'], Market.US, DAY, DAY)
    assert calls == ['aaa', 'ccc', 'ddd']
    assert not second.failures


def test_longbridge_token_rotation_does_not_inherit_monthly_rejections(monkeypatch):
    calls = []

    def post(_session, url, *, headers, **kwargs):
        calls.append(headers['Authorization'])
        response = requests.Response()
        response.status_code = 400
        response._content = b'{"code":301607}'
        return response

    monkeypatch.setattr(requests.Session, 'post', post)
    monkeypatch.setattr('evoquant.providers.longbridge._wait_for_request_slot', lambda: None)
    monkeypatch.setenv('LONGBRIDGE_APP_KEY', 'rotating-app')
    monkeypatch.setenv('LONGBRIDGE_APP_SECRET', 'test')
    for token in ('first', 'first', 'renewed', 'renewed'):
        monkeypatch.setenv('LONGBRIDGE_ACCESS_TOKEN', token)
        provider = LongbridgeProvider.from_env()
        provider.sync_bars(['TEMP'], Market.US, DAY, DAY)
        assert '301607' in provider.failures['TEMP']
    assert calls == ['first', 'renewed']
