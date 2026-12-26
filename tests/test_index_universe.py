import json
from dataclasses import replace
import pandas as pd
import pytest

from evoquant.domain import Market
from evoquant.providers.index_universe import parse_us, parse_cn, validate_components
from evoquant.services.bar_sync import BarSyncJobService
from evoquant.services.instruments import InstrumentMaster, InstrumentRecord
from evoquant.services.stock_pool import StockPoolService
from evoquant.storage import PostgreSQLStore


def test_us_share_class_tickers_are_normalized_and_keep_index():
    rows = parse_us(pd.DataFrame({'Symbol': ['BRK.B', 'BF.B'], 'Security': ['Berkshire', 'Brown']}), 'SP500')
    assert [row.symbol for row in rows] == ['BRK-B', 'BF-B']
    assert all(row.index_membership == 'SP500' for row in rows)


def test_cn_codes_preserve_leading_zeroes_and_exchange():
    rows = parse_cn(pd.DataFrame({'成份券代码Constituent Code': ['1', '600519'], '成份券名称Constituent Name': ['平安银行', '贵州茅台'], '交易所Exchange': ['深圳证券交易所', '上海证券交易所']}), 'CSI800')
    assert [(row.symbol, row.exchange) for row in rows] == [('000001', 'SZ'), ('600519', 'SH')]
    with pytest.raises(ValueError):
        validate_components(rows, 'CSI800')


def test_universe_replacement_preserves_old_quotes_and_limits_sync_to_active_members(tmp_path):
    store = PostgreSQLStore(); master = InstrumentMaster(store)
    old = InstrumentRecord('OLD', Market.US, 'old', '', '', 'USD', '', 'ALL', True, 1)
    master.upsert_many([old])
    with store.connection() as conn:
        conn.execute("""INSERT INTO market_bars VALUES
            ('OLD','US','2024-01-02',10,11,9,10,100,1000,1,0,0,0,'fixture','2024-01-03')""")
    with pytest.raises(ValueError):
        master.replace_universe(Market.US, [])
    assert master.list_by_market(Market.US)[0].tradable
    new = replace(old, symbol='NEW', index_membership='SP400')
    master.replace_universe(Market.US, [new])
    assert [row.symbol for row in master.list_by_market(Market.US)] == ['NEW']
    rows = master.list_by_market(Market.US, include_inactive=True)
    assert {row.symbol: row.tradable for row in rows} == {'NEW': True, 'OLD': False}
    page = StockPoolService(store).page(page=1, page_size=50, market=Market.US, query='')
    assert [row['symbol'] for row in page['items']] == ['NEW']
    assert BarSyncJobService(store).create_job(Market.US, mode='initial').target_symbols == ('NEW',)
    with store.connection() as conn:
        assert conn.execute("SELECT close FROM market_bars WHERE symbol='OLD'").fetchone()['close'] == 10
    from evoquant.services.universe_history import export_history

    path = tmp_path / 'observed.jsonl'
    assert export_history(store, path, Market.US, observations=True) == 2
    observations = [json.loads(line) for line in path.read_text().splitlines()]
    assert [row['members'][0]['symbol'] for row in observations] == ['OLD', 'NEW']
    assert [row['members'][0]['index_membership'] for row in observations] == ['ALL', 'SP400']
    with pytest.raises(ValueError, match='没有'):
        export_history(store, tmp_path / 'verified.jsonl', Market.US)
    with pytest.raises(ValueError, match='重复'):
        master.replace_universe(Market.US, [old, old])
    assert [row.symbol for row in master.list_by_market(Market.US) if row.tradable] == ['NEW']


def test_legacy_us_backfill_alias_advises_migration_without_changing_flags():
    from pathlib import Path
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    result = subprocess.run([sys.executable, 'tools/backfill_us_daily_bars.py', '--help'],
                            cwd=root, capture_output=True, text=True, check=True, timeout=20)
    assert 'backfill_daily_bars.py --market US' in result.stderr
    assert '--apply' in result.stdout and '--market' in result.stdout
