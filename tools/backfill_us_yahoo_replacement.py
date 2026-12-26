"""用 Yahoo 完整序列回补 Tiingo 历史缺口，先备份并检查覆盖。"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import timedelta
import gzip
import json
import os
from pathlib import Path
from statistics import median
import sys
from urllib.parse import quote

from psycopg2.errors import LockNotAvailable
from psycopg2.extras import execute_values

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from evoquant.domain import Market, utc_now
from evoquant.providers.failover import _valid
from evoquant.providers.yahoo import YahooFinanceProvider
from evoquant.services.kline_completeness import market_sessions
from evoquant.storage import PostgreSQLStore


def download_segments(provider, symbols, start, end):
    """拆分历史请求，只拼接重叠日复权价格一致的同源序列。"""
    midpoint = start + (end-start)//2
    left = provider.sync_bars(symbols, Market.US, start, midpoint+timedelta(days=21))
    right = provider.sync_bars(symbols, Market.US, midpoint-timedelta(days=21), end)
    by_symbol = defaultdict(dict)
    for bar in right:
        if bar.adjusted and _valid(bar):
            by_symbol[bar.symbol][bar.session] = bar
    early = defaultdict(dict)
    for bar in left:
        if bar.adjusted and _valid(bar):
            early[bar.symbol][bar.session] = bar
    output = []
    for symbol in symbols:
        a, b = early[symbol], by_symbol[symbol]
        overlap = a.keys() & b.keys()
        if len(overlap) >= 5 and all(abs(a[day].close/b[day].close-1) <= .001 for day in overlap):
            output.extend(({**a, **b}).values())
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--limit', type=int)
    parser.add_argument('--segmented', action='store_true', help='用带重叠交易日的两段 Yahoo 历史请求')
    parser.add_argument('--apply', type=Path, help='写入前保存完整 Tiingo 旧序列的目录')
    args = parser.parse_args()
    os.environ.pop('EVOQUANT_US_PROXY', None)
    now = utc_now()
    start = now.date().replace(year=now.year-10, day=min(now.day, 28) if now.month == 2 else now.day)
    sessions = market_sessions(Market.US, start, now)
    scheduled = {day.isoformat() for day in sessions}
    end = sessions[-1].isoformat()
    store = PostgreSQLStore()
    provider = YahooFinanceProvider()
    with store.connection() as conn:
        symbols = [row['symbol'] for row in conn.execute("""
            SELECT i.symbol FROM instruments i JOIN market_bars b USING (market,symbol)
            LEFT JOIN instrument_listing_dates d USING (market,symbol)
            WHERE i.market='US' AND i.tradable=1 GROUP BY i.symbol
            HAVING COUNT(DISTINCT b.source)=1 AND MIN(b.source)='tiingo'
            AND MIN(b.adjusted)=1 AND MIN(b.session)>GREATEST(?, COALESCE(MIN(d.listing_date), ?))
            ORDER BY MIN(b.session), i.symbol
            """, (sessions[0].isoformat(), sessions[0].isoformat())).fetchall()][:args.limit]
    if args.apply:
        args.apply.mkdir(mode=0o700, parents=True, exist_ok=False)
    print(json.dumps({'candidates': len(symbols), 'end': end}), flush=True)
    def download(symbols):
        start, end = sessions[0], sessions[-1]+timedelta(days=1)
        if args.segmented:
            return download_segments(provider, symbols, start, end)
        return provider.sync_bars(symbols, Market.US, start, end)

    added = changed = 0
    for offset in range(0, len(symbols), 8):
        batch = symbols[offset:offset+8]
        try:
            bars = download(batch)
        except Exception:
            print(json.dumps({'download_failed': batch}), flush=True)
            continue
        missing = [symbol for symbol in batch if not any(bar.symbol == symbol for bar in bars)]
        if missing:
            try:
                bars.extend(download(missing))
            except Exception:
                print(json.dumps({'retry_failed': missing}), flush=True)
        received = defaultdict(dict)
        for bar in bars:
            if bar.adjusted and _valid(bar):
                received[bar.symbol][bar.session.isoformat()] = bar
        for symbol in batch:
            new = received[symbol]
            if not new:
                continue
            try:
                with store.connection() as conn:
                    if args.apply:
                        conn.execute("SET LOCAL lock_timeout='30s'")
                        conn.execute('LOCK TABLE market_bars IN SHARE ROW EXCLUSIVE MODE')
                    old_rows = [dict(row) for row in conn.execute(
                        "SELECT * FROM market_bars WHERE market='US' AND symbol=? ORDER BY session", (symbol,)
                    ).fetchall()]
                    old = {row['session']: row['close'] for row in old_rows}
                    new_days = (new.keys() & scheduled) - old.keys()
                    if not new_days or len(old) < 30 or not old.keys() <= new.keys() or any(
                        row['source'] != 'tiingo' or not row['adjusted'] for row in old_rows
                    ):
                        continue
                    ratios = [old[day] / new[day].close for day in sorted(old)[-60:]]
                    factor = median(ratios)
                    if factor <= 0 or max(abs(ratio/factor-1) for ratio in ratios) > .005:
                        continue
                    if args.apply:
                        backup = args.apply / f'{quote(symbol, safe="")}.json.gz'
                        with gzip.open(backup, 'xt', encoding='utf-8') as stream:
                            json.dump(old_rows, stream, allow_nan=False)
                        stamp = utc_now().isoformat()
                        selected = [new[day] for day in sorted(old.keys() | new_days)]
                        rows = [(bar.symbol, 'US', bar.session.isoformat(), bar.open, bar.high, bar.low, bar.close,
                                 bar.volume, bar.amount, 1, int(bar.suspended), int(bar.limit_up), int(bar.limit_down),
                                 bar.source, stamp) for bar in selected]
                        cursor = conn.cursor().raw_cursor
                        execute_values(cursor, """INSERT INTO market_bars
                            (symbol,market,session,open,high,low,close,volume,amount,adjusted,suspended,
                             limit_up,limit_down,source,updated_at) VALUES %s
                            ON CONFLICT(symbol,market,session) DO UPDATE SET
                            open=excluded.open,high=excluded.high,low=excluded.low,close=excluded.close,
                            volume=excluded.volume,amount=excluded.amount,adjusted=excluded.adjusted,
                            suspended=excluded.suspended,limit_up=excluded.limit_up,limit_down=excluded.limit_down,
                            source=excluded.source,updated_at=excluded.updated_at""", rows, page_size=1000)
                        metadata = [(symbol, 'US', bar.session.isoformat(), bar.source, *bar.adjustment.original_ohlc,
                                     bar.adjustment.factor, bar.adjustment.cash_dividend, bar.adjustment.split_ratio)
                                    for bar in selected if bar.adjustment is not None]
                        execute_values(cursor, """INSERT INTO market_bar_adjustments
                            (symbol,market,session,source,original_open,original_high,original_low,original_close,
                             adjustment_factor,cash_dividend,split_ratio) VALUES %s
                            ON CONFLICT(symbol,market,session,source) DO UPDATE SET
                            original_open=excluded.original_open,original_high=excluded.original_high,
                            original_low=excluded.original_low,original_close=excluded.original_close,
                            adjustment_factor=excluded.adjustment_factor,cash_dividend=excluded.cash_dividend,
                            split_ratio=excluded.split_ratio""", metadata, page_size=1000)
                    changed += 1
                    added += len(new_days)
            except LockNotAvailable:
                print(json.dumps({'lock_timeout': symbol}), flush=True)
        print(json.dumps({'checked': offset+len(batch), 'eligible': changed, 'new_bars': added}), flush=True)


if __name__ == '__main__':
    main()
