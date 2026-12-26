"""固定 A5、A6 的选股和资金分配，仅开放调仓与保护规则。"""
from typing import Literal, Self

from pydantic import Field, model_validator

from ..control import KEY, Strict
from ..portfolio_exploration.models import Strategy

FORMULA = "lag(close, 5) / lag(close, 60) - 1"
NAMES = {"periodic": "定期", "staggered": "分批", "event": "事件", "hybrid": "混合"}
TRACKS = {"A": ("periodic", "staggered"), "B": ("event",), "C": ("hybrid",)}


class Rule(Strategy):
    formula: Literal[FORMULA] = FORMULA
    allocation: Literal["rank"] = "rank"
    max_positions: Literal[12] = 12
    overlay: Literal[False] = False
    exit_formula: None = None
    market: Literal["standard", "gradual"] = "standard"
    defense: Literal["standard", "staged", "blended"] = "standard"
    mode: Literal["periodic", "staggered", "event", "hybrid"] = "periodic"
    rebalance: Literal[5, 10, 15, 20] = 20
    batches: Literal[1, 2, 3, 4] = 1
    review: Literal[1, 2, 5] = 1
    trend_days: Literal[0, 10, 20, 40, 60] = 0
    retain: int = Field(default=4, ge=0, le=12)

    @model_validator(mode="after")
    def validate_mode(self) -> Self:
        if (self.mode in {"hybrid", "staggered"}) != (self.batches > 1):
            raise ValueError("只有混合和分批策略必须设置两批以上")
        if self.rebalance % self.batches:
            raise ValueError("调仓周期须能被批数整除")
        if self.mode in {"hybrid", "event"}:
            if self.review >= self.rebalance // self.batches:
                raise ValueError("事件检查间隔需小于相邻两次定期调整的间隔")
        elif self.trend_days or self.review != 1:
            raise ValueError("非事件模式须填 review=1 和 trend_days=0")
        return self


class Plan(Strict):
    id: str = Field(pattern=KEY, max_length=59)
    objective: str = Field(min_length=1, max_length=1000)
    budget: int = Field(ge=1, le=100)


class Idea(Strict):
    strategy: Rule
    hypothesis: str = Field(min_length=1, max_length=450)
