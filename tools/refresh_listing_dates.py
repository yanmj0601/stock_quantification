"""补齐当前股票池上市日期；运行前加载受限环境配置，不触发行情下载。"""
import argparse
import logging

from evoquant.api import _default_provider_factory
from evoquant.domain import Market
from evoquant.services.instruments import InstrumentMaster
from evoquant.services.listing_dates import ListingDateService
from evoquant.storage import PostgreSQLStore


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--market', choices=['US', 'CN', 'ALL'], default='ALL')
    parser.add_argument('--force', action='store_true')
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    store = PostgreSQLStore()
    try:
        for market in (Market.CN, Market.US):
            if args.market not in ('ALL', market.value):
                continue
            symbols = [i.symbol for i in InstrumentMaster(store).list_by_market(market) if i.tradable]
            provider = _default_provider_factory(market, store)
            for offset in range(0, len(symbols), 25):
                ListingDateService(store).refresh(market, symbols[offset:offset+25], provider, force=args.force)
                logging.info('上市日期补齐 market=%s processed=%d total=%d', market.value,
                             min(offset+25, len(symbols)), len(symbols))
    finally:
        store.close()


if __name__ == '__main__':
    main()
