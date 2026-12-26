"""按交易日缺口增量回补美股和 A 股日线；默认只盘点。"""
from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import replace
from datetime import date, timedelta
import json
import logging
import os
from pathlib import Path
import subprocess
import sys

import psycopg2
from psycopg2.extras import execute_values

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from evoquant.domain import Market, utc_now
from evoquant.providers.base import ProviderBar
from evoquant.providers.baostock import BaostockProvider
from evoquant.providers.failover import _valid
from evoquant.providers.tiingo import TiingoProvider
from evoquant.providers.yahoo import YahooFinanceProvider, yahoo_proxy
from evoquant.services.kline_completeness import market_sessions
from evoquant.services.price_adjustments import overlap_scale
from evoquant.storage import PostgreSQLStore

LOGGER = logging.getLogger(__name__)


class BackfillTiingo(TiingoProvider):
    """同一次回补遇到供应商限流时暂停该数据源。"""

    rate_limited = False

    def _request_symbol_prices(self, requests, symbol, start, end):
        if self.rate_limited:
            return []
        try:
            return super()._request_symbol_prices(requests, symbol, start, end)
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code == 429:
                self.rate_limited = True
            raise


def gap_ranges(sessions: list[str], present: dict[str, float]) -> list[tuple[set[str], str, str]]:
    """仅请求连续缺口，并带最近的已存日线用于校验复权衔接。"""
    result = []
    first = None
    for index, day in enumerate(sessions + ['']):
        if day and day not in present:
            if first is None:
                first = index
            continue
        if first is not None:
            result.append((set(sessions[first:index]), sessions[max(0, first - 1)],
                           sessions[min(index, len(sessions) - 1)]))
            first = None
    return result


def baostock_batch(symbols: list[str], start: date, end: date) -> list[ProviderBar]:
    """SDK 卡住或连接断开时终止本批子进程，让其余股票继续。"""
    result = subprocess.run(
        [sys.executable, '-c', """
import contextlib
from dataclasses import asdict
from datetime import date
import json
import sys
from evoquant.domain import Market
from evoquant.providers.baostock import BaostockProvider
with contextlib.redirect_stdout(sys.stderr):
    rows = BaostockProvider().sync_bars(sys.argv[3:], Market.CN, date.fromisoformat(sys.argv[1]), date.fromisoformat(sys.argv[2]))
print(json.dumps([asdict(row) for row in rows], default=str))
""", start.isoformat(), end.isoformat(), *symbols],
        capture_output=True, check=True, timeout=120,
    )
    return [ProviderBar(**{**row, 'market': Market(row['market']),
                          'session': date.fromisoformat(row['session'])})
            for row in json.loads(result.stdout)]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--market', choices=['US', 'CN'], default='US')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--symbol', action='append', default=[])
    parser.add_argument('--years', type=int, default=10, choices=range(1, 11))
    parser.add_argument('--source', choices=['baostock', 'yfinance:ohlc-v2', 'tiingo'],
                        help='只处理指定来源的缺口')
    parser.add_argument('--gap-before', type=date.fromisoformat, help='只补缺口日期早于此日期的区段')
    parser.add_argument('--yahoo-direct', action='store_true', help='回补时直连 Yahoo')
    args = parser.parse_args()
    if args.yahoo_direct:
        os.environ.pop('EVOQUANT_YAHOO_PROXY', None)
        os.environ.pop('EVOQUANT_US_PROXY', None)
    market = Market(args.market)
    now = utc_now()
    start = now.date().replace(year=now.year - args.years, day=28) if now.month == 2 and now.day == 29 else now.date().replace(year=now.year - args.years)
    sessions = [day.isoformat() for day in market_sessions(market, start, now)]
    db = psycopg2.connect(os.environ['EVOQUANT_DB_URL'], connect_timeout=10)
    try:
        with db, db.cursor() as cur:
            cur.execute("""SELECT i.symbol, d.listing_date
                FROM instruments i LEFT JOIN instrument_listing_dates d USING (market,symbol)
                WHERE i.market=%s AND i.tradable=1 ORDER BY i.symbol""", (market.value,))
            universe = {symbol: listed for symbol, listed in cur if not args.symbol or symbol in args.symbol}
            cur.execute("""SELECT symbol,session,close,source,adjusted FROM market_bars
                WHERE market=%s AND symbol=ANY(%s) AND session BETWEEN %s AND %s""",
                (market.value, list(universe), sessions[0], sessions[-1]))
            cached = defaultdict(dict)
            sources = defaultdict(set)
            for symbol, session, close, source, adjusted in cur:
                cached[symbol][session] = close
                sources[symbol].add((source, adjusted))
        groups = defaultdict(dict)
        skipped = 0
        for symbol, listed in universe.items():
            desired = [day for day in sessions if not listed or day >= listed]
            source_set = sources[symbol]
            if len(source_set) > 1 or (source_set and not next(iter(source_set))[1]):
                skipped += 1
                continue
            source = next(iter(source_set))[0] if source_set else ('baostock' if market is Market.CN else 'yfinance:ohlc-v2')
            if source not in ({'baostock', 'yfinance:ohlc-v2'} if market is Market.CN else {'tiingo', 'yfinance:ohlc-v2'}):
                skipped += 1
                continue
            if args.source and args.source != source:
                continue
            for missing, first, last in gap_ranges(desired, cached[symbol]):
                if args.gap_before:
                    cutoff = args.gap_before.isoformat()
                    missing = {day for day in missing if day < cutoff}
                if missing:
                    groups[source, first, last][symbol] = missing
        target = sum(len(days) for group in groups.values() for days in group.values())
        print(json.dumps(dict(market=market.value, start=sessions[0], end=sessions[-1], symbols=len(universe),
                              candidate_gaps=target, skipped_symbols=skipped)), flush=True)
        if not args.apply or not target:
            return
        if market is Market.US:
            PostgreSQLStore(os.environ['EVOQUANT_DB_URL']).close()
        with db, db.cursor() as cur:
            cur.execute("SELECT provider,config,encrypted_api_key FROM data_source_settings WHERE provider IN ('yahoo','tiingo')")
            config = {name: (json.loads(settings), secret) for name, settings, secret in cur}
        yahoo, _ = config.get('yahoo', ({}, None))
        tiingo, secret = config.get('tiingo', ({}, None))
        key = None
        if market is Market.US and secret and os.environ.get('EVOQUANT_CREDENTIAL_KEY'):
            from cryptography.fernet import Fernet
            key = Fernet(os.environ['EVOQUANT_CREDENTIAL_KEY'].encode()).decrypt(secret.encode()).decode()
        providers = {'baostock': BaostockProvider(),
                     'yfinance:ohlc-v2': YahooFinanceProvider(proxy=None if args.yahoo_direct else yahoo_proxy(yahoo.get('proxy'))),
                     'tiingo': BackfillTiingo(api_key=key, proxy=tiingo.get('proxy'), allow_missing_key=True,
                                             request_delay_seconds=0.25, max_retries=1)}
        failures = inserted = requested = 0
        reasons = defaultdict(int)
        # 优先补最新缺口，再补较早的历史区段。
        for (source, first, last), group in sorted(groups.items(), key=lambda item: item[0][2], reverse=True):
            provider = providers[source]
            symbols = list(group)
            if source == 'tiingo' and (not provider.api_key or provider.rate_limited):
                failures += len(symbols)
                continue
            batch_size = 8 if source == 'baostock' else 20
            for offset in range(0, len(symbols), batch_size):
                batch = symbols[offset:offset + batch_size]
                end = date.fromisoformat(last) + (timedelta(days=1) if source == 'yfinance:ohlc-v2' else timedelta())
                request_start = date.fromisoformat(first)
                align_overlap = source == 'yfinance:ohlc-v2' or (source == 'baostock' and bool(args.gap_before))
                if align_overlap:
                    request_start -= timedelta(days=21)
                    end += timedelta(days=21)
                try:
                    received = (baostock_batch(batch, request_start, end) if source == 'baostock'
                                else provider.sync_bars(batch, market, request_start, end))
                except subprocess.TimeoutExpired:
                    LOGGER.warning('BaoStock 回补超时，区间=%s至%s，股票=%s', first, last, ','.join(batch))
                    reasons['provider_batch_timeout'] += len(batch)
                    received = []
                except Exception:
                    LOGGER.warning('下载失败，来源=%s，区间=%s至%s，股票数=%d', source, first, last, len(batch))
                    received = []
                if source == 'tiingo' and provider.rate_limited:
                    LOGGER.warning('Tiingo 已限流（HTTP 429），本轮停止向该来源发请求')
                per_symbol = defaultdict(dict)
                for bar in received:
                    if bar.symbol in group and bar.market is market and bar.source == source and bar.adjusted and _valid(bar):
                        per_symbol[bar.symbol][bar.session.isoformat()] = bar
                writes = []
                metadata = {}
                for symbol in batch:
                    rows = per_symbol[symbol]
                    anchors = {day for day in (first, last) if day in cached[symbol]}
                    valid = [bar for day, bar in rows.items() if day in group[symbol] and not bar.suspended]
                    if not valid:
                        failures += 1
                        reasons['no_valid_gap_bars'] += 1
                        continue
                    if align_overlap and cached[symbol]:
                        factor = overlap_scale(rows, cached[symbol], group[symbol])
                        if factor is None:
                            failures += 1
                            reasons['unstable_or_insufficient_overlap'] += 1
                            continue
                        valid = [replace(bar, open=bar.open * factor, high=bar.high * factor,
                                         low=bar.low * factor, close=bar.close * factor,
                                         amount=bar.amount * factor) for bar in valid]
                    elif anchors and (not anchors.issubset(rows) or any(
                        abs(rows[day].close / cached[symbol][day] - 1) > 0.005 for day in anchors
                    )):
                        failures += 1
                        reasons['anchor_mismatch'] += 1
                        continue
                    for bar in valid:
                        if bar.adjustment:
                            source_ohlc = bar.adjustment.original_ohlc
                            metadata[bar.symbol, bar.session.isoformat()] = (
                                bar.symbol, market.value, bar.session.isoformat(), bar.source,
                                *source_ohlc, bar.close / source_ohlc[-1],
                                bar.adjustment.cash_dividend, bar.adjustment.split_ratio,
                            )
                    writes.extend((bar.symbol, market.value, bar.session.isoformat(), bar.open, bar.high, bar.low,
                                   bar.close, bar.volume, bar.amount, 1, 0, int(bar.limit_up), int(bar.limit_down),
                                   source, utc_now().isoformat()) for bar in valid)
                if writes:
                    with db, db.cursor() as cur:
                        if market is Market.US:
                            # 与整段换源串行，避免慢请求把上一来源的日线写回新序列。
                            cur.execute('LOCK TABLE market_bars IN SHARE ROW EXCLUSIVE MODE')
                            cur.execute("""SELECT DISTINCT symbol FROM market_bars
                                WHERE market=%s AND symbol=ANY(%s) AND (source<>%s OR adjusted<>1)""",
                                (market.value, batch, source))
                            changed = {row[0] for row in cur}
                            writes = [row for row in writes if row[0] not in changed]
                            reasons['source_changed'] += len(changed)
                        rows = execute_values(cur, """INSERT INTO market_bars
                            (symbol,market,session,open,high,low,close,volume,amount,adjusted,suspended,
                             limit_up,limit_down,source,updated_at) VALUES %s
                            ON CONFLICT (symbol,market,session) DO NOTHING RETURNING symbol, session""", writes, fetch=True)
                        new_metadata = [metadata[key] for key in rows if key in metadata]
                        if new_metadata:
                            execute_values(cur, """INSERT INTO market_bar_adjustments
                                (symbol,market,session,source,original_open,original_high,original_low,original_close,
                                 adjustment_factor,cash_dividend,split_ratio) VALUES %s
                                ON CONFLICT (symbol,market,session,source) DO NOTHING""", new_metadata)
                        inserted += len(rows)
                requested += len(batch)
                print(json.dumps(dict(requested=requested, inserted=inserted, failed_ranges=failures,
                                      source=source, start=first, end=last, reasons=dict(reasons))), flush=True)
                if source == 'tiingo' and provider.rate_limited:
                    break
        print(json.dumps(dict(inserted=inserted, still_missing=target-inserted, failed_ranges=failures, reasons=dict(reasons))), flush=True)
    finally:
        db.close()


if __name__ == '__main__':
    main()
