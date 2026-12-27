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


CATALOG = {
    item.key: item for item in (
        Strategy('pair-v1', '双股再平衡（示例）', '1.0', 'pair', Market.US,
                 ('AAPL', 'MSFT'), 'AAPL',
                 '两只股票目标权重各 45%，偏离目标超过 5 个百分点时调整。仅用于体验模拟账户。'),
    )
}
