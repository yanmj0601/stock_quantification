"""无需数据库即可运行的业务规则回归测试。"""
from dataclasses import replace
from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from evoquant.domain import Market
from evoquant.services.auto_sync import AutoBarSyncService
from evoquant.services.market_data import MarketBar








def test_cn_universe_excludes_foreign_currency_b_shares():
    from evoquant.providers.baostock import _is_cn_stock
    assert _is_cn_stock('SH', '600000')
    assert _is_cn_stock('SZ', '301001')
    assert not _is_cn_stock('SH', '900901')
    assert not _is_cn_stock('SZ', '200002')
