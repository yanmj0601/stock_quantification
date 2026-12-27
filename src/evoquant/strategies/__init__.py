"""随应用镜像交付的可信策略。每份发布定义独占一个模拟账户。"""
from dataclasses import dataclass

from evoquant.domain import Market


@dataclass(frozen=True)
class Strategy:
    key: str
    name: str
    version: str
    module: str
    market: Market
    symbols: tuple[str, ...]
    benchmark: str
    description: str
    capital: int = 100_000
    lookback: int = 1
    fee_bps: int = 5
    us_security_ids: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if self.lookback < 1:
            raise ValueError('回看窗口至少需要一个交易日')
        pinned = dict(self.us_security_ids)
        if pinned and (self.market != Market.US or len(pinned) != len(self.us_security_ids)
                       or len(set(pinned.values())) != len(pinned)
                       or not set(pinned) <= set(self.symbols) | {self.benchmark}
                       or any(not k.strip() or k.startswith('unverified:') for k in pinned.values())):
            raise ValueError('动态池证券编号无效、重复或与策略范围不符')


CATALOG = {
    item.key: item for item in (
        Strategy('pair-v2', '双股再平衡（示例）', '2.0', 'pair_v2', Market.US,
                 ('AAPL', 'MSFT'), 'AAPL',
                 '两只股票目标权重各 45%，偏离目标超过 5 个百分点时调整。仅用于体验模拟账户。'),
    )
}

# 历史版本只用于复核，不能以新逻辑覆盖已有账户。
ARCHIVED = {
    'pair-v1': Strategy('pair-v1', '双股再平衡（示例）', '1.0', 'pair', Market.US,
                        ('AAPL', 'MSFT'), 'AAPL',
                        '两只股票目标权重各 45%，偏离目标超过 5 个百分点时调整。仅用于体验模拟账户。'),
}
