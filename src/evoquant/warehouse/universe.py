"""读取有生效日期和首次可知日期的完整历史成分快照。"""
from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Annotated, Literal, Self

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]
Ticker = Annotated[str, StringConstraints(pattern=r'^[A-Z0-9][A-Z0-9.-]{0,29}$')]
UNKNOWN = {'nan', 'n/a', 'null', 'none', 'unknown', '未知', '未分类', '不详', '-', '--'}


class Constituent(BaseModel):
    """代码变化时须显式指定具有同一证券身份的冻结行情列。"""

    model_config = ConfigDict(extra='forbid', strict=True)
    symbol: Ticker
    security_id: Text
    series_symbol: Ticker | None = None
    listed_on: date
    delisted_on: date | None = None
    sector: Text
    index_membership: Text

    @property
    def column(self) -> str:
        return self.series_symbol or self.symbol

    @model_validator(mode='after')
    def validate_member(self) -> Self:
        if self.delisted_on and self.delisted_on <= self.listed_on:
            raise ValueError('退市日必须晚于上市日')
        if self.sector.casefold() in UNKNOWN:
            raise ValueError('缺少真实行业归属')
        if self.security_id.casefold() in UNKNOWN or self.index_membership.casefold() in UNKNOWN:
            raise ValueError('缺少证券身份或指数归属')
        return self


class Snapshot(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    market: Literal['US', 'CN']
    effective_on: date
    known_on: date
    valid_through: date
    source: Text
    classification: Text
    members: list[Constituent] = Field(min_length=1)

    @model_validator(mode='after')
    def validate_snapshot(self) -> Self:
        if self.source.casefold() in UNKNOWN or self.classification.casefold() in UNKNOWN:
            raise ValueError('缺少来源或行业分类版本')
        if self.source.casefold() in {'observed', 'prior', 'sec_nport_etf_holdings'}:
            raise ValueError('当前名单或基金持仓观测不能充当历史指数成分')
        if self.valid_through < max(self.effective_on, self.known_on):
            raise ValueError('无有效且已知的历史区间')
        for key in ('symbol', 'security_id', 'column'):
            if len({getattr(item, key) for item in self.members}) != len(self.members):
                raise ValueError(f'快照成员 {key} 重复')
        return self


def read_snapshots(path: Path, market: str = 'US') -> Iterator[Snapshot]:
    """逐行校验，不把整个原始清单载入内存。"""
    keys: set[tuple[date, date]] = set()
    identities: dict[str, str] = {}
    columns: dict[str, str] = {}
    with path.open(encoding='utf-8') as source:
        for number, line in enumerate(source, start=1):
            try:
                record = Snapshot.model_validate_json(line)
            except ValidationError as exc:
                error = exc.errors(include_input=False, include_url=False)[0]
                raise ValueError(f"快照第 {number} 行 {error['loc']} {error['msg']}") from exc
            if record.market != market:
                raise ValueError(f'快照第 {number} 行市场与任务不符')
            key = record.effective_on, record.known_on
            if key in keys:
                raise ValueError(f'快照第 {number} 行生效日和可知日重复')
            keys.add(key)
            for item in record.members:
                if identities.setdefault(item.column, item.security_id) != item.security_id:
                    raise ValueError(f'行情列 {item.column} 被不同证券复用')
                if columns.setdefault(item.security_id, item.column) != item.column:
                    raise ValueError(f'证券 {item.security_id} 更名后须统一行情列')
            yield record
    if not keys:
        raise ValueError('历史成分文件为空')


def history_grid(path: Path, dates: pd.Index, symbols: pd.Index, *,
                 market: str = 'US') -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """供严格加载和缺口核验共用。只选收盘时生效且已知的最新完整版本。"""
    if (dates.empty or symbols.empty or not dates.is_unique or not dates.is_monotonic_increasing
            or not symbols.is_unique or any(not isinstance(s, str) or not s for s in symbols)):
        raise ValueError('日期应严格递增，行情列应唯一且非空')
    if any(not isinstance(d, str) or date.fromisoformat(d).isoformat() != d for d in dates):
        raise ValueError('日期必须为 ISO 交易日字符串')
    days = np.array([date.fromisoformat(d).toordinal() for d in dates])
    columns = {symbol: i for i, symbol in enumerate(symbols)}
    best = np.zeros(len(days), dtype=np.int64)
    covered = np.zeros(len(days), dtype=bool)
    totals = np.zeros(len(days), dtype=int)
    labels = np.full((len(days), len(symbols)), '', dtype=object)
    for record in read_snapshots(path, market):
        effective, known = record.effective_on.toordinal(), record.known_on.toordinal()
        # 先选最新生效版本，再选同一版本最新修订。到期后不恢复被覆盖的旧版本。
        priority = effective * 10_000_000 + known
        take = (days >= max(effective, known)) & (priority > best)
        best[take] = priority
        covered[take] = days[take] <= record.valid_through.toordinal()
        rows = np.flatnonzero(take & covered)
        if not len(rows):
            continue
        totals[rows] = len(record.members)
        values = np.full(len(symbols), '', dtype=object)
        changes = []
        for item in record.members:
            if item.listed_on.toordinal() > days[rows[0]]:
                totals[rows[days[rows] < item.listed_on.toordinal()]] -= 1
            if item.delisted_on:
                totals[rows[days[rows] >= item.delisted_on.toordinal()]] -= 1
            column = columns.get(item.column)
            if column is None:
                continue
            values[column] = item.sector
            if item.listed_on.toordinal() > days[rows[0]] or item.delisted_on:
                changes.append((column, item))
        labels[rows] = values
        for column, item in changes:
            unavailable = days[rows] < item.listed_on.toordinal()
            if item.delisted_on:
                unavailable |= days[rows] >= item.delisted_on.toordinal()
            labels[rows[unavailable], column] = ''
    # 已过期的新版本可能覆盖仍在有效期的旧版本。资料核验不能沿用旧行。
    labels[~covered] = ''
    totals[~covered] = 0
    return covered, totals, labels


def load_history(path: Path, dates: pd.Index, symbols: pd.Index, *,
                 market: str = 'US', coverage: list[dict] | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    """严格核验时，每个交易日都需有当时可知且与训练股有交集的快照。"""
    covered, totals, labels = history_grid(path, dates, symbols, market=market)
    if not covered.all():
        raise ValueError(f'历史快照未覆盖交易日 {dates[np.flatnonzero(~covered)[0]]}')
    members = labels != ''
    empty = np.flatnonzero(~members.any(axis=1))
    if len(empty):
        raise ValueError(f'{dates[empty[0]]} 成分与冻结股票池无有效覆盖')
    if coverage is not None:
        for i, day in enumerate(dates):
            matched = int(members[i].sum())
            coverage.append(dict(date=day, members=int(totals[i]), matched=matched,
                                 sectors=len(set(labels[i]) - {''}), coverage=matched / int(totals[i])))
    mask = pd.DataFrame(members, index=dates, columns=symbols)
    mask.attrs['coverage'] = (members.sum(axis=1) / totals).tolist()
    return mask, pd.DataFrame(labels, index=dates, columns=symbols, dtype=object)
