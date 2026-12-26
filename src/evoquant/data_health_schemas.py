"""数据管理响应契约，与前端完善度统计口径保持一致。"""
from typing import Any
from pydantic import BaseModel, Field


class CompletenessThreshold(BaseModel):
    threshold: float = Field(description='完善度下界，包含等于；三个档位累计统计')
    symbols: int
    ratio: float = Field(description='达标股票数/本市场当前可交易股票总数')


class KlineCompleteness(BaseModel):
    calendar_available: bool
    window_start: str | None
    as_of_session: str | None
    assessed_symbols: int
    unknown_listing_symbols: int
    not_yet_listed_symbols: int
    listing_date_source: str
    thresholds: list[CompletenessThreshold]


class MarketDataOverview(BaseModel):
    market: str
    total_symbols: int
    covered_symbols: int
    bar_count: int
    history_250_symbols: int
    coverage: float
    first_session: str | None
    latest_session: str | None
    oldest_latest_session: str | None
    active_job: dict[str, Any] | None
    completeness: KlineCompleteness


class DataHealthOverview(BaseModel):
    dataset_count: int
    markets: list[MarketDataOverview]
    raw_fields: list[str]
