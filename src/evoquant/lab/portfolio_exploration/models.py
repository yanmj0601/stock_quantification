"""组合策略可改范围。实验模型无权指定账户、行情、成本或审批状态。"""
from typing import Literal

from pydantic import Field

from ..control import KEY, Strict


class Strategy(Strict):
    formula: str = Field(min_length=1, max_length=1200)
    rebalance: int = Field(default=10, ge=1, le=63)
    max_positions: int = Field(default=12, ge=6, le=15)
    overlay: bool = False
    retain: int = Field(default=0, ge=0, le=8)
    allocation: Literal['equal', 'inverse_vol', 'rank'] = 'equal'
    market: Literal['standard', 'off', 'gradual'] = 'standard'
    defense: Literal['standard', 'off', 'staged'] = 'standard'
    exit_formula: str | None = Field(default=None, min_length=1, max_length=1200)


class Experiment(Strict):
    id: str = Field(pattern=KEY, max_length=59)
    objective: str = Field(min_length=1, max_length=1000)
    budget: int = Field(ge=1, le=100)
    seed: Strategy
    max_drawdown: float = Field(default=.30, gt=0, lt=1)
    min_improvement: float = Field(default=.002, ge=0, lt=1)


class Idea(Strict):
    hypothesis: str = Field(min_length=1, max_length=450)
    strategy: Strategy
