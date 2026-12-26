from __future__ import annotations
from pydantic import BaseModel, Field
from evoquant.domain import Market


class ScheduleUpdate(BaseModel):
    enabled: bool


class ManualInstrumentCreate(BaseModel):
    market: Market
    symbol: str = Field(min_length=1, max_length=20)
    name: str = Field(default='', max_length=120)


class BarSyncJobCreate(BaseModel):
    mode: str = "incremental"
    batch_size: int = 25


class BarSyncRetryCreate(BaseModel):
    batch_size: int = 25
