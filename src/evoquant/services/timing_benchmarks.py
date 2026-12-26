"""按股票对比同期标的涨跌幅，按组合对比 ETF 买入持有。"""

from bisect import bisect_left, bisect_right
from collections import defaultdict
import csv
from datetime import date
from functools import lru_cache
from math import isfinite
from pathlib import Path
from statistics import fmean, median

from evoquant.services.timing_experiment import tradable

ETF_BENCHMARKS = ('SPY', 'QQQ')


@lru_cache(maxsize=8)
def read_etf_closes(path: Path, modified: int) -> dict[str, dict[str, float]]:
    closes: dict[str, dict[str, float]] = defaultdict(dict)
    with path.open(encoding='utf-8-sig', newline='') as stream:
        for row in csv.DictReader(stream):
            symbol = row['symbol'].strip().upper()
            price = float(row['close'])
            if symbol in ETF_BENCHMARKS and isfinite(price) and price > 0:
                closes[symbol][row['session']] = price
    return dict(closes)


def curve_metrics(curve: list[float]) -> dict[str, float]:
    peak = curve[0]
    drawdown = 0.0
    for value in curve:
        peak = max(peak, value)
        drawdown = max(drawdown, 1 - value / peak)
    return {'net_return': curve[-1] - 1, 'max_drawdown': drawdown}


def compound(curves: list[list[float]]) -> list[float]:
    combined = [1.0]
    for curve in curves:
        base = combined[-1]
        combined.extend(base * value for value in curve[1:])
    return combined


def compare_etfs(data: dict, closes: dict[str, dict[str, float]]) -> dict:
    scheduled = sorted({day for prices in closes.values() for day in prices})
    by_phase = defaultdict(list)
    for block in data['blocks']:
        by_phase[block['phase']].append(block)
    output = {}
    for phase, blocks in by_phase.items():
        blocks.sort(key=lambda block: block['start'])
        if any(left['end'] >= right['start'] for left, right in zip(blocks, blocks[1:])):
            continue
        strategy = []
        etfs = {symbol: [] for symbol in ETF_BENCHMARKS}
        for block in blocks:
            sessions = block.get('session_dates') or scheduled[
                bisect_left(scheduled, block['start']):bisect_right(scheduled, block['end'])
            ]
            accounts = [row.get('equity', []) for row in block['symbols'].values()]
            expected_points = block['sessions'] + 1
            if not accounts or any(len(curve) != expected_points or curve[0] <= 0 for curve in accounts):
                break
            strategy.append([fmean(value / curve[0] for value, curve in zip(values, accounts, strict=True))
                             for values in zip(*accounts, strict=True)])
            for symbol, curves in etfs.items():
                prices = closes.get(symbol, {})
                before = bisect_left(scheduled, block['start']) - 1
                if (not sessions or sessions[0] != block['start'] or sessions[-1] != block['end']
                        or len(sessions) != block['sessions'] or before < 0
                        or not all(day in prices for day in sessions)
                        or scheduled[before] not in prices):
                    continue
                base = prices[scheduled[before]]
                curves.append([1.0, *(prices[day] / base for day in sessions)])
        if len(strategy) != len(blocks):
            continue
        strategy_metrics = curve_metrics(compound(strategy))
        benchmarks = {symbol: curve_metrics(compound(curves))
                      for symbol, curves in etfs.items() if len(curves) == len(blocks)}
        output[phase] = {'strategy': strategy_metrics, 'benchmarks': benchmarks}
    return output


def _stock_group(rows: list[dict]) -> dict:
    """每股只占一个样本，显式保留空仓跑赢的数量。"""
    count = len(rows)
    excess = [row['excess'] for row in rows]
    wins = sum(value > 0 for value in excess)
    return dict(
        count=count, outperformed=wins, tied=excess.count(0),
        beat_rate=wins / count if count else None,
        mean_stock_return=fmean(row['stock_return'] for row in rows) if count else None,
        mean_strategy_return=fmean(row['strategy_return'] for row in rows) if count else None,
        mean_excess=fmean(excess) if count else None,
        median_excess=median(excess) if count else None,
        no_trade=sum(not row['traded'] for row in rows),
        idle_wins=sum(not row['traded'] and row['excess'] > 0 for row in rows),
    )


def compare_stocks(block: dict, bars: dict) -> dict:
    """回放结束后写入逐股相对表现。起点不随买入信号变化，避免漏算踏空。"""
    sessions = [date.fromisoformat(d) for d in block['session_dates']]
    groups = defaultdict(list)
    for symbol, result in block['symbols'].items():
        prices = bars.get(symbol, {})
        first = next((day for day in sessions if day in prices and tradable(prices[day])), None)
        result['stock_comparison'] = None
        if first is None:
            continue
        last = next(day for day in reversed(sessions) if day in prices and tradable(prices[day]))
        entry, end = prices[first].open, prices[last].close
        net = result['net_return']
        if not (isfinite(net) and isfinite(entry) and entry > 0 and isfinite(end) and end > 0):
            continue
        move = end / entry - 1
        excess = net - move
        # 在收益率相等时消除浮点运算引入的尾差。
        row = dict(start=first.isoformat(), end=last.isoformat(), stock_return=move,
                   strategy_return=net, excess=0. if abs(excess) <= 1e-12 else excess,
                   traded=bool(result['points']))
        result['stock_comparison'] = row
        groups['all'].append(row)
        groups['up' if move > 0 else 'down' if move < 0 else 'flat'].append(row)
    return {**{name: _stock_group(groups[name]) for name in ('all', 'up', 'down', 'flat')},
            'unavailable': len(block['symbols']) - len(groups['all'])}
