from __future__ import annotations
from dataclasses import fields, is_dataclass
from datetime import date, datetime
from enum import Enum
from types import MappingProxyType
from typing import Any, Callable, Mapping
from fastapi import FastAPI
from evoquant.domain import Market
from evoquant.providers.base import MarketDataProvider, ProviderInstrument
from evoquant.services.bar_sync import BarSyncJobService
from evoquant.services.instruments import InstrumentRecord
from evoquant.providers.index_universe import UNIVERSE_IDS
from evoquant.storage import PostgreSQLStore

ProviderFactory = Callable[[Market], MarketDataProvider]


def _store(app: FastAPI) -> PostgreSQLStore:
    if app.state.store is None:
        with app.state.store_lock:
            if app.state.store is None:
                app.state.store = PostgreSQLStore()
    return app.state.store


def _provider_factory(app: FastAPI) -> ProviderFactory:
    return app.state.provider_factory


def _default_provider_factory(market: Market, store=None) -> MarketDataProvider:
    from evoquant.providers.failover import FailoverProvider
    from evoquant.providers.yahoo import YahooFinanceProvider, yahoo_proxy
    from evoquant.services.data_sources import DataSourceSettings
    if store is not None:
        DataSourceSettings(store).ensure_defaults()
    yahoo_config = DataSourceSettings(store).get('yahoo') if store is not None else {}
    # 每台主机的出网路径不同。显式空值表示直连，不沿用开发机的 Docker 代理。
    yahoo = YahooFinanceProvider(proxy=yahoo_proxy(yahoo_config.get('proxy')))
    if market is Market.US:
        from evoquant.providers.longbridge import LongbridgeProvider
        from evoquant.providers.tiingo import TiingoProvider
        config = DataSourceSettings(store).get('tiingo') if store is not None else {}
        tiingo = TiingoProvider(api_key=config.get('api_key'), proxy=config.get('proxy'), allow_missing_key=True)
        longbridge = LongbridgeProvider.from_env()
        if longbridge is not None:
            return FailoverProvider(yahoo, longbridge, tiingo)
        return FailoverProvider(yahoo, tiingo)
    if market is Market.CN:
        from evoquant.providers.baostock import BaostockProvider
        return FailoverProvider(BaostockProvider(), yahoo)
    raise RuntimeError(f"{market.value} sync is not supported yet")


def _index_id(market: Market) -> str:
    if market not in UNIVERSE_IDS:
        raise RuntimeError(f"{market.value} sync is not supported yet")
    return UNIVERSE_IDS[market]


def _run_bar_sync_job(app: FastAPI, job_id: str, market: Market) -> None:
    BarSyncJobService(_store(app)).run_job(job_id, lambda: _provider_factory(app)(market))


def _instrument_record(item: ProviderInstrument) -> InstrumentRecord:
    return InstrumentRecord(
        symbol=item.symbol,
        market=item.market,
        name=item.name,
        name_zh=item.name_zh,
        exchange=item.exchange,
        currency=item.currency,
        sector=item.sector,
        index_membership=item.index_membership,
        tradable=item.tradable,
        lot_size=item.lot_size,
    )


def _jsonable(value: Any) -> Any:
    if is_dataclass(value):
        return {
            field.name: _jsonable(getattr(value, field.name)) for field in fields(value)
        }
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, MappingProxyType | Mapping):
        return {key: _jsonable(nested) for key, nested in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonable(nested) for nested in value]
    return value
