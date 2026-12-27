"""从只读行情库冻结独立美股研究窗口，保留原股票训练与验证归属。"""
import argparse
from contextlib import closing
import csv
from datetime import date, datetime, timedelta
from itertools import groupby
import logging
from math import isfinite
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import psycopg2

from evoquant.domain import Market, utc_now
from evoquant.warehouse.quotes import checked_prices
from evoquant.warehouse.inputs import digest, save
from evoquant.warehouse.inputs import batch_path, read_manifest
from evoquant.services.kline_completeness import market_sessions
from evoquant.storage import PostgresCursorWrapper


def vix_window(path: Path, required: list[str]) -> dict[str, float]:
    data = {}
    needed = set(required)
    with path.open(encoding='utf-8-sig') as stream:
        for row in csv.DictReader(stream):
            stamp = datetime.strptime(row['DATE'], '%m/%d/%Y').date().isoformat()
            if stamp in needed:
                value = float(row['CLOSE'])
                if stamp in data or not isfinite(value) or value <= 0:
                    raise ValueError(f'VIX 数值无效或日期重复 {stamp}')
                data[stamp] = value
    if needed - data.keys():
        raise ValueError(f'缺少决策所需 VIX {min(needed - data.keys())}')
    return {stamp: data[stamp] for stamp in required}


def export_prices(rows, days: list[str], output: Path) -> dict:
    """仅剔除无效行。以交易所日历切段，保留短历史和内部缺口两侧的数据。"""
    selected = {}
    index = {day: i for i, day in enumerate(days)}
    with output.open('x', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['symbol', 'session', 'open', 'high', 'low', 'close', 'volume'])
        for symbol, block in groupby(checked_prices(rows, index), key=lambda row: row[0]):
            bars = []
            spans = []
            changes = []
            sources = set()
            for row in block:
                _, stamp, o, h, low, c, vol, source = row
                i = index[stamp]
                if not spans or i > spans[-1][1]+1:
                    spans.append([i, i])
                else:
                    spans[-1][1] = i
                    if bars[-1][-1] != source:
                        gap = o/bars[-1][5]-1
                        changes.append(dict(session=stamp, opening_gap=gap))
                sources.add(source)
                bars.append(row)
            if not bars:
                continue
            first, last = spans[0][0], spans[-1][1]
            selected[symbol] = dict(first=days[first], last=days[last], sessions=len(bars),
                                    missing_inside=last-first+1-len(bars), sources=sorted(sources),
                                    spans=[[days[i], days[j]] for i, j in spans], changes=changes)
            writer.writerows(row[:-1] for row in bars)
    return selected


def fetch_benchmarks(sessions: list[str]) -> dict[str, dict[str, float]]:
    """整段采用同一来源，禁止按日拼接不同复权基准。"""
    from evoquant.providers.yahoo import YahooFinanceProvider

    symbols = ['SPY', 'QQQ']
    bars = YahooFinanceProvider().sync_bars(
        symbols, Market.US, date.fromisoformat(sessions[0]), date.fromisoformat(sessions[-1]))
    prices = {s: {} for s in symbols}
    for bar in bars:
        if bar.adjusted and isfinite(bar.close) and bar.close > 0:
            series = prices[bar.symbol]
            day = bar.session.isoformat()
            if day in series:
                raise ValueError(f'{bar.symbol} 基准日期重复 {day}')
            series[day] = bar.close
    for symbol, series in prices.items():
        if sorted(series) != sessions:
            raise ValueError(f'{symbol} 复权基准未覆盖指定交易日')
    return prices


def freeze(root: Path, name: str, start: date, end: date, vix: Path, *,
           fetch_etfs: bool = False) -> None:
    old = read_manifest(root)
    folder = batch_path(root/'windows', name)
    if folder.exists() or start >= end or old['market'] != 'US':
        raise ValueError('请使用新窗口、有效起止日期与美股原始清单')
    calendar = market_sessions(Market.US, start-timedelta(days=15), utc_now())
    if end > calendar[-1]:
        raise ValueError('窗口末日尚未收盘')
    days = [d.isoformat() for d in calendar if start <= d <= end]
    if not days:
        raise ValueError('区间无交易日')
    previous = max(d for d in calendar if d < start).isoformat()
    vix_rows = vix_window(vix, [previous, *days])
    old_split = old['symbol_split']
    symbols = old_split['train'] + old_split['validation']
    folder.parent.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=folder.parent) as tmp:
        base = Path(tmp)/'inputs'
        base.mkdir()
        prices, index = base/'us-repaired.csv', base/'vix-research.csv'
        with closing(psycopg2.connect(os.environ['EVOQUANT_DB_URL'], connect_timeout=10)) as db:
            db.set_session(readonly=True, isolation_level='REPEATABLE READ')
            with db.cursor(name='research_window') as cursor:
                cursor.itersize = 25000
                PostgresCursorWrapper(cursor).execute("""
                    SELECT symbol,session,open,high,low,close,volume,source FROM market_bars
                    WHERE market='US' AND adjusted=1 AND suspended=0 AND session=ANY(?)
                      AND symbol=ANY(?) ORDER BY symbol,session
                """, (days, symbols))
                sources = export_prices(cursor, days, prices)
            benchmarks = {}
            sessions = [previous, *days]
            with db.cursor() as cursor:
                for code in ('SPY', 'QQQ'):
                    PostgresCursorWrapper(cursor).execute("""
                        SELECT session,close,source FROM benchmark_bars WHERE market='US'
                        AND symbol=? AND session=ANY(?) AND adjusted=1 AND suspended=0 ORDER BY session
                    """, (code, sessions))
                    rows = cursor.fetchall()
                    if ([r[0] for r in rows] == sessions and len({r[2] for r in rows}) == 1
                            and all(isfinite(r[1]) and r[1] > 0 for r in rows)):
                        benchmarks[code] = {r[0]: r[1] for r in rows}
        if fetch_etfs and len(benchmarks) < 2:
            benchmarks = fetch_benchmarks(sessions)
        split = {k: [s for s in v if s in sources] for k, v in old_split.items()}
        if not split['train'] or not split['validation']:
            raise ValueError('有效样本不足，不能保持原分组')
        with index.open('x', newline='') as stream:
            writer = csv.writer(stream)
            writer.writerow(['session', 'close'])
            writer.writerows(vix_rows.items())
        meta = {k: old[k] for k in ('market', 'initial_cash', 'fee_rate', 'borrow_rate')}
        meta.update(session_dates=days, symbol_split=split, etf_closes=benchmarks, coverage=sources,
                    gap_policy="split",
                    data_sha256=digest(prices), vix_sha256=digest(index))
        save(base/'manifest.json', meta)
        read_manifest(Path(tmp))
        folder.mkdir()
        base.rename(folder/'inputs')
    logging.info('完成窗口 %s，交易日 %d，训练 %d，验证 %d，完整基准 %s', name, len(days),
                 len(split['train']), len(split['validation']), list(benchmarks))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('var/research'))
    parser.add_argument('--window', required=True)
    parser.add_argument('--start', type=date.fromisoformat, required=True)
    parser.add_argument('--end', type=date.fromisoformat, required=True)
    parser.add_argument('--vix', type=Path, required=True)
    parser.add_argument('--fetch-etfs', action='store_true', help='库内基准不足时从 Yahoo 获取两只 ETF 的全期复权收盘价')
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    try:
        freeze(args.root, args.window, args.start, args.end, args.vix, fetch_etfs=args.fetch_etfs)
    except psycopg2.Error as exc:
        raise SystemExit(f'行情只读查询失败，数据库状态 {exc.pgcode or "连接不可用"}') from None


if __name__ == '__main__':
    main()
