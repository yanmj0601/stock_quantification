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


class PoolSummary(BaseModel):
    session: str
    phase: str
    known_at: str
    effective_on: str
    scanned: int
    members: int
    companies: int
    joins: int
    exits: int
    pending: int
    reasons: dict[str, int]
    secondary: int
    expected: int
    checked: int
    failed: int
    gaps: int


class CheckStatus(BaseModel):
    session: str
    phase: str
    state: str
    attempts: int
    updated_at: str
    error: str
    failures: int
    checked: int


class MarketDataOverview(BaseModel):
    target_session: str | None
    expected: int
    arrived: int
    missing: int
    exempt: int
    pool: PoolSummary | None
    maintenance: CheckStatus | None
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


class ArchiveProgress(BaseModel):
    session: str
    total: int
    complete: int
    decade: int
    partial: int
    review: int
    retry: int
    pending: int
    bars: int
    checked_at: str | None
    enabled: bool


class DataHealthOverview(BaseModel):
    scheduler_owner: str | None
    archive: ArchiveProgress | None
    dataset_count: int
    markets: list[MarketDataOverview]
    raw_fields: list[str]
