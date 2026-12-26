from datetime import date
from dataclasses import replace

from evoquant.domain import Market
from evoquant.providers.base import ProviderBar
from evoquant.providers.failover import FailoverProvider


DAY = date(2026, 10, 15)


def bar(symbol, source='main'):
    return ProviderBar(symbol, Market.US, DAY, 10, 12, 9, 11, 100, 1100,
                       True, False, False, False, source)


class Fake:
    def __init__(self, name, responses):
        self.name, self.responses, self.calls = name, iter(responses), []

    def sync_bars(self, symbols, *args):
        self.calls.append(list(symbols))
        value = next(self.responses)
        if isinstance(value, Exception):
            raise value
        return value


def test_retry_only_missing_symbols_then_backup():
    main = Fake('main', [[bar('A')], []])
    backup = Fake('backup', [[bar('B', 'backup')]])
    result = FailoverProvider(main, backup).sync_bars(['A', 'B'], Market.US, DAY, DAY)
    assert main.calls == [['A', 'B'], ['B']]
    assert backup.calls == [['B']]
    assert [(x.symbol, x.source) for x in result] == [('A', 'main'), ('B', 'backup')]


def test_exception_and_invalid_prices_are_retried():
    main = Fake('main', [RuntimeError('offline'), [replace(bar('A'), close=float('nan'))]])
    backup = Fake('backup', [[bar('A', 'backup')]])
    assert FailoverProvider(main, backup).sync_bars(['A'], Market.US, DAY, DAY)[0].source == 'backup'
    assert len(main.calls) == 2


def test_primary_recovery_does_not_call_backup():
    main = Fake('main', [[], [bar('A')]])
    backup = Fake('backup', [])
    assert len(FailoverProvider(main, backup).sync_bars(['A'], Market.US, DAY, DAY)) == 1
    assert not backup.calls


def test_backup_failure_keeps_successful_primary_data():
    main = Fake('main', [[bar('A')], []])
    backup = Fake('backup', [RuntimeError('no credentials')])
    assert [x.symbol for x in FailoverProvider(main, backup).sync_bars(['A', 'B'], Market.US, DAY, DAY)] == ['A']


def test_adjustment_rounding_does_not_trigger_failover():
    main = Fake('main', [[replace(bar('A'), high=48.04979699999999, close=48.049797)]])
    backup = Fake('backup', [])
    assert len(FailoverProvider(main, backup).sync_bars(['A'], Market.US, DAY, DAY)) == 1
    assert not backup.calls


def test_third_source_only_gets_remaining_symbols_and_can_refetch():
    main = Fake('main', [[bar('A')], []])
    backup = Fake('backup', [[bar('B', 'backup')]])
    third = Fake('third', [[bar('C', 'third')], [bar('C', 'third')]])
    provider = FailoverProvider(main, backup, third)
    result = provider.sync_bars(['A', 'B', 'C'], Market.US, DAY, DAY)
    assert [(x.symbol, x.source) for x in result] == [('A', 'main'), ('B', 'backup'), ('C', 'third')]
    assert third.calls == [['C']]
    assert provider.refetch_selected('C', Market.US, DAY, DAY) == [bar('C', 'third')]
    assert third.calls == [['C'], ['C']]


def test_scheduled_sync_tries_backup_when_primary_only_has_an_older_bar():
    from datetime import timedelta

    previous = replace(bar('A'), session=DAY - timedelta(days=1))
    primary = Fake('main', [[previous], [previous]])
    backup = Fake('backup', [[bar('A', 'backup')]])
    provider = FailoverProvider(primary, backup)
    provider.required_session = DAY

    result = provider.sync_bars(['A'], Market.US, previous.session, DAY)

    assert result == [bar('A', 'backup')]


def test_failure_reasons_distinguish_sources_and_are_scoped_to_request(caplog):
    primary = Fake('yfinance', [RuntimeError('secret-proxy'), [], [bar('A')]])
    backup = Fake('longbridge', [[]])
    backup.failures = {'A': '长桥月度标的额度已满（301607）', 'B': 'https://secret-proxy'}
    provider = FailoverProvider(primary, backup)

    assert provider.sync_bars(['A', 'B'], Market.US, DAY, DAY) == []
    assert 'Yahoo' in provider.failures['A']
    assert '长桥月度标的额度已满（301607）' in provider.failures['A']
    assert '长桥' in provider.failures['B']
    assert 'secret-proxy' not in str(provider.failures) + caplog.text
    assert provider.sync_bars(['A'], Market.US, DAY, DAY) == [bar('A')]
    assert provider.failures == {}


def test_exhausted_sources_keep_diagnostic_for_unavailable_target_day():
    previous = replace(bar('A'), session=date(2026, 10, 14))
    primary = Fake('baostock', [[previous], [previous]])
    backup = Fake('yfinance', [[replace(bar('A'), close=float('nan'))]])
    provider = FailoverProvider(primary, backup)
    provider.required_session = DAY
    assert provider.sync_bars(['A'], Market.US, previous.session, DAY) == [previous]
    assert '缺少目标交易日日线' in provider.failures['A']
    assert '日线数据无效' in provider.failures['A']
