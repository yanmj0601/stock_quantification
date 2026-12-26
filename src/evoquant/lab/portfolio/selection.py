"""收盘时点选择行业和个股，候选得分只能改变行业内排序。"""
from __future__ import annotations

from dataclasses import dataclass
from math import ceil
from typing import Literal, Protocol

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

from evoquant.services.research_panel import Panel
from evoquant.services.strength import scores as legacy_scores


class MarketPanel(Protocol):
    open: pd.DataFrame
    close: pd.DataFrame
    volume: pd.DataFrame
    spy: pd.Series
    qqq: pd.Series | None
    vix: pd.Series
    sectors: pd.DataFrame | None
    members: pd.DataFrame | None


class Rules(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)

    initial_cash: float = Field(100_000., gt=0)
    fee_rate: float = Field(.001, ge=0, le=.1)
    slippage: float = Field(.0005, ge=0, le=.1)
    start: str | None = None
    folds: int = Field(3, gt=0)
    rebalance: int = Field(10, gt=0)
    lookback: int = Field(60, ge=2)
    short: int = Field(20, ge=1)
    min_turnover: float = Field(1e6, ge=0)
    max_positions: int = Field(12, ge=1, le=15)
    position_cap: float = Field(.15, gt=0, le=1)
    sector_cap: float = Field(.4, gt=0, le=1)
    buy_cap: float = Field(1., ge=0, le=1)
    sector_mode: Literal["auto", "required", "off"] = "auto"
    min_sector_size: int = Field(3, ge=1)
    min_sectors: int = Field(2, ge=1)
    min_coverage: float = Field(.95, gt=0, le=1)
    sector_fraction: float = Field(.35, gt=0, le=1)
    stock_fraction: float = Field(1., gt=0, le=1)
    ranking: Literal["momentum", "quality", "breakout", "legacy"] = "momentum"
    dynamic: bool = True
    drawdown_trigger: float = Field(.15, gt=0, le=1)
    retain: int = Field(0, ge=0)

    @model_validator(mode="after")
    def validate_horizons(self) -> Rules:
        if self.short >= self.lookback:
            raise ValueError("短周期须小于长周期")
        if self.ranking == "legacy" and self.lookback != 60:
            raise ValueError("旧榜单须沿用 60 日收益窗口")
        return self


@dataclass(frozen=True)
class Ranking:
    indices: np.ndarray
    groups: dict[str, np.ndarray]
    leaders: list[str]
    budget: float
    breadth: float
    coverage: float | None
    blocked: bool
    historical: bool


def _percentile(values: np.ndarray) -> np.ndarray:
    return pd.Series(values).rank(pct=True).to_numpy()


class Selection:
    def __init__(self, panel: MarketPanel, rules: Rules, *, timing: pd.DataFrame | None,
                 scores: pd.DataFrame | None) -> None:
        self.p = panel
        self.rules = rules
        symbols, days = panel.close.columns, panel.close.index
        if (not days.is_monotonic_increasing or not days.is_unique or not symbols.is_unique
                or not len(symbols) or len(days) < rules.lookback + 2):
            raise ValueError("组合交易日或股票池无效，须预留预热与评估期")

        def aligned(frame: pd.DataFrame) -> pd.DataFrame:
            if not frame.index.equals(days) or not frame.columns.equals(symbols):
                raise ValueError("股票与交易日未对齐")
            return frame

        for series in (panel.spy, panel.vix):
            if series is None or not series.index.equals(days):
                raise ValueError("SPY 或 VIX 日期未对齐")
        self.days = list(days)
        self.symbols = list(symbols)
        if rules.start is None:
            self.start = rules.lookback + 1
        else:
            self.start = self.days.index(rules.start)
            if self.start <= rules.lookback:
                raise ValueError("测试期开始前的预热不足")
        self.spy = panel.spy.to_numpy(float)
        self.vix = panel.vix.to_numpy(float)
        if not (np.isfinite(self.spy) & (self.spy > 0)).all():
            raise ValueError("主基准 SPY 缺失或价格无效")
        if not (np.isfinite(self.vix[self.start-1:]) & (self.vix[self.start-1:] > 0)).all():
            raise ValueError("滞后 VIX 缺失")
        self.qqq = None
        if panel.qqq is not None and panel.qqq.index.equals(days):
            qqq = panel.qqq.to_numpy(float)
            if (np.isfinite(qqq) & (qqq > 0))[self.start-1:].all():
                self.qqq = qqq
        historical = rules.sector_mode != "off"
        if rules.sector_mode == "required" and (panel.members is None or panel.sectors is None):
            raise ValueError("行业任务须同时提供历史成分和行业映射")
        if historical and panel.sectors is not None and panel.members is None:
            raise ValueError("行业归属不得独立于历史成分输入")
        self.members = self.sectors = None
        self.overlap = np.ones(len(days))
        if historical and panel.members is not None:
            if not all(pd.api.types.is_bool_dtype(t) for t in panel.members.dtypes):
                raise ValueError("历史成员必须为布尔矩阵")
            self.members = aligned(panel.members).to_numpy(bool, na_value=False)
            if "coverage" in panel.members.attrs:
                self.overlap = np.asarray(panel.members.attrs["coverage"], dtype=float)
                if (self.overlap.shape != (len(days),) or
                        not ((self.overlap >= 0) & (self.overlap <= 1)).all()):
                    raise ValueError("历史成分与冻结股票池的覆盖率无效")
            if panel.sectors is not None:
                labels = aligned(panel.sectors).fillna("")
                self.sectors = labels.to_numpy(object)
                if not all(isinstance(v, str) for v in pd.unique(self.sectors.ravel())):
                    raise ValueError("行业映射须使用字符串代码")
        self.close = panel.close.to_numpy(float)
        self.open = aligned(panel.open).to_numpy(float)
        self.volume = aligned(panel.volume).to_numpy(float)
        self.valid = (np.isfinite(self.close) & (self.close > 0) & np.isfinite(self.open)
                      & (self.open > 0) & np.isfinite(self.volume) & (self.volume > 0))
        self.timing = aligned(timing).to_numpy(float) if timing is not None else None
        if self.timing is not None and (np.any(self.timing < 0) or np.any(self.timing > 1)):
            raise ValueError("择时信号须为 0 至 1 的收盘目标权重或缺失值")
        self.scores = aligned(scores).to_numpy(float) if scores is not None else None
        if self.scores is not None and np.isinf(self.scores).any():
            raise ValueError("候选分数须为有限值")
        self.legacy = Panel(panel.close, panel.volume, panel.spy, rules.min_turnover)

    def rank(self, i: int) -> Ranking:
        """排名窗口只到当日，任何缺口都会使整个窗口失效。"""
        cfg = self.rules
        window = slice(i-cfg.lookback, i+1)
        recent = slice(i-cfg.short+1, i+1)
        usable = self.valid[window].all(axis=0)
        if self.members is not None:
            usable &= self.members[i]
        if cfg.min_turnover:
            usable &= np.median(self.close[recent] * self.volume[recent], axis=0) >= cfg.min_turnover
        indices = np.flatnonzero(usable)
        valid = indices
        coverage = None
        if self.sectors is not None:
            valid = indices[self.sectors[i, indices] != ""]
            coverage = min(float(self.overlap[i]), len(valid) / len(indices)) if len(indices) else 0.
        prices = self.close[window][:, valid]
        r_short = prices[-1] / prices[-cfg.short-1] - 1
        r_long = prices[-1] / prices[0] - 1
        above = prices[-1] > prices[-min(cfg.lookback, 50):].mean(axis=0)
        breadth = float(above.mean()) if len(valid) else 0.
        trend = self.spy[i] >= self.spy[i-cfg.lookback+1:i+1].mean()
        budget = (0. if breadth < .25 or self.vix[i] >= 40 else
                  .4 if not trend or breadth < .4 or self.vix[i] >= 30 else
                  .75 if breadth < .55 or self.vix[i] >= 25 else 1.)
        if self.scores is not None:
            score = self.scores[i, valid]
            if not np.isfinite(score).all():
                raise ValueError("合格股票须全部提供有限的候选分数")
        elif cfg.ranking == "quality":
            risk = np.std(prices[1:] / prices[:-1] - 1, axis=0)
            score = (r_short + r_long) / (risk + .005)
        elif cfg.ranking == "breakout":
            score = prices[-1] / np.max(prices[:-1], axis=0)
        elif cfg.ranking == "legacy":
            previous = legacy_scores(self.legacy, i)
            score = previous["score"].reindex(self.p.close.columns[valid]).to_numpy() if len(valid) else np.array([])
        else:
            score = None

        def ordered(m: np.ndarray) -> np.ndarray:
            strength = score[m] if score is not None else _percentile(r_short[m]) + _percentile(r_long[m])
            order = np.lexsort((self.p.close.columns.to_numpy()[valid[m]], -strength))
            return valid[m[order]]

        if self.sectors is None:
            return Ranking(indices, {"": ordered(np.arange(len(valid)))}, [""], budget, breadth,
                           coverage, False, False)
        industry = self.sectors[i, valid]
        groups = {}
        factors = []
        for key in sorted(set(industry)):
            m = np.flatnonzero(industry == key)
            if len(m) < cfg.min_sector_size:
                continue
            groups[key] = ordered(m)
            factors.append([np.median(r_short[m]), np.median(r_long[m]), above[m].mean()])
        leaders = []
        if groups:
            # 同日各行业都减去相同的 SPY 收益，降序分位保持不变。
            ranks = sum(_percentile(x) for x in np.asarray(factors).T)
            order = np.argsort(-ranks, kind="stable")
            leaders = [list(groups)[j] for j in order[:ceil(len(groups)*cfg.sector_fraction)]]
        blocked = coverage < cfg.min_coverage or len(groups) < cfg.min_sectors
        return Ranking(indices, groups, leaders, budget, breadth, coverage, blocked, True)

    def weights(self, rank: Ranking, group: str, held: np.ndarray, i: int,
                scaled: bool) -> tuple[np.ndarray, float]:
        cfg = self.rules
        dynamic = cfg.dynamic and group not in {"B", "G0"}
        budget = rank.budget if dynamic else 1.
        if dynamic and scaled:
            budget *= .5
        goal = np.zeros(len(held))
        if rank.blocked or not len(rank.indices):
            return goal, 0.
        if group in {"B", "C"}:
            goal[rank.indices] = budget / len(rank.indices)
            return goal, budget
        names = list(rank.groups) if group in {"D", "F"} else rank.leaders
        if group == "F" and len(names) > cfg.max_positions:
            return goal, 0.
        all_names = group in {"D", "E"}
        if not all_names:
            names = names[:cfg.max_positions]
        if not names:
            return goal, 0.
        per_sector = min(budget / len(names), cfg.sector_cap) if rank.historical else budget
        slots, extra = divmod(cfg.max_positions, len(names))
        for j, name in enumerate(names):
            ordered = rank.groups[name]
            if not len(ordered):
                continue
            if all_names:
                goal[ordered] = per_sector / len(ordered)
                continue
            n = min(slots + int(j < extra), ceil(len(ordered) * cfg.stock_fraction))
            if cfg.retain:
                near = ordered[:n+cfg.retain]
                ordered = np.r_[near[held[near]], ordered[~held[ordered]]]
            selected = ordered[:n]
            if group == "H":
                allowed = held[selected] | (self.timing[i, selected] > 0)
                selected = selected[allowed]
            goal[selected] = min(cfg.position_cap, per_sector / n)
        return goal, budget
