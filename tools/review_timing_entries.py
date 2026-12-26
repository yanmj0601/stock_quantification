"""只读冻结报告，拆分开仓、加仓和卖点，核对逐股收益改善的分布。"""
from argparse import ArgumentParser
from collections.abc import Iterator
import json
from pathlib import Path

import numpy as np
import pandas as pd

from evoquant.research.frozen import read_frozen
from evoquant.research.inputs import save
from evoquant.research.registry import batch_path, read_manifest


def point_rows(points: list[dict], index: dict, close: np.ndarray, low: np.ndarray) -> Iterator[dict]:
    """按成交开盘到第 N 根收盘，区间缺线直接留空，退出后上涨同样记正数。"""
    previous = 0.
    opened = None
    for p in points:
        if p['kind'] != 'fill':
            continue
        old, previous = previous, p['target_weight']
        if p['forced']:
            opened = None
            continue
        action = '开仓' if old == 0 else '退出' if previous == 0 else '加仓' if previous > old else '减仓'
        i = index[p['session']]
        if action == '开仓':
            opened = i
        price = p['price']
        row = dict(action=action, signal=p['signalSession'], day=p['session'], reason=p['reason'],
                   price=price, target=previous, fee=p['fee'], false_entry=None, missed=None,
                   held=i-opened if action == '退出' and opened is not None else None)
        for n in (1, 3, 5, 10, 20):
            future = close[i:i+n]
            valid = len(future) == n and np.isfinite(future).all()
            row[f'move{n}'] = float(future[-1]/price - 1) if valid else None
            if n == 5 and valid:
                if action == '开仓':
                    row['false_entry'] = int(low[i:i+n].min() <= .97*price)
                if action == '退出':
                    row['missed'] = int(future[-1] >= 1.03*price)
        yield row


def review(root: Path, batch: str) -> None:
    folder = batch_path(root, batch)
    manifest = read_manifest(root)
    days = manifest['session_dates']
    index = {d: i for i, d in enumerate(days)}
    selected, _, candidate = read_frozen(folder, manifest)
    parent = selected['parent']
    if not parent:
        raise ValueError('逐笔对照需要有父版本的实验批次')
    bars = pd.read_csv(root/'inputs/us-repaired.csv', keep_default_na=False,
                       usecols=['session','symbol','close','low','volume'], dtype={'symbol': str})
    prices = bars.set_index(['session', 'symbol'])
    zero_volume = set(prices.index[prices.volume == 0])
    prices = prices.loc[prices.volume > 0]
    close, low = [prices[k].unstack().reindex(days) for k in ('close', 'low')]
    del bars, prices
    returns, fees, records = {}, {}, []
    for name in (batch, parent):
        if name == batch:
            report = candidate
            del candidate
        else:
            _, _, report = read_frozen(batch_path(root, name), manifest)
        for block in report['blocks']:
            phase = block['phase']
            symbols = block['symbols']
            if list(symbols) != manifest['symbol_split'][phase] or block['session_dates'] != days:
                raise ValueError('日期或股票分组不匹配')
            returns[name, phase] = np.array([row['net_return'] for row in symbols.values()])
            fees[name, phase] = float(np.mean([row['trading_fee'] for row in symbols.values()])
                                      / manifest['initial_cash'])
            for symbol, row in symbols.items():
                records.extend(dict(batch=name, phase=phase, symbol=symbol, **event) for event in
                               point_rows(row['points'], index, close[symbol].values, low[symbol].values))
        del report, block, symbols
    frame = pd.DataFrame(records)
    frame['zero_volume'] = [int(key in zero_volume) for key in zip(frame.day, frame.symbol)]
    summary = frame.groupby(['batch', 'phase', 'action', 'reason'], sort=False).agg(
        成交数=('day', 'size'), 零成交量=('zero_volume', 'sum'), 次日退出=('held', lambda d: (d == 1).sum()),
        一日样本=('move1', 'count'), 一日均值=('move1', 'mean'),
        三日样本=('move3', 'count'), 三日均值=('move3', 'mean'),
        五日样本=('move5', 'count'), 五日均值=('move5', 'mean'),
        十日样本=('move10', 'count'), 十日均值=('move10', 'mean'), 二十日样本=('move20', 'count'),
        二十日均值=('move20', 'mean'), 假买点率=('false_entry', 'mean'), 卖飞率=('missed', 'mean'))
    effects = {}
    for phase in manifest['symbol_split']:
        diff = returns[batch, phase] - returns[parent, phase]
        effects[phase] = dict(count=len(diff), better=int(sum(diff > 1e-10)), worse=int(sum(diff < -1e-10)),
                              mean_delta=float(diff.mean()), median_delta=float(np.median(diff)),
                              exclude_best_5=float(np.sort(diff)[:-5].mean()) if len(diff) > 5 else None,
                              parent_fee_ratio=fees[parent, phase], candidate_fee_ratio=fees[batch, phase])
    path = folder/'timing-review.json'
    if not path.exists() or json.loads(path.read_bytes()) != effects:
        save(path, effects)
    frame.columns = ['批次','分组','股票','动作','信号日','成交日','原因','成交价','目标仓位','手续费',
                     '五日假买点','五日卖飞','退出时持有交易日数','一日涨跌','三日涨跌','五日涨跌','十日涨跌','二十日涨跌','零成交量']
    frame.to_csv(folder/'逐笔复盘.csv', index=False, encoding='utf-8-sig')
    summary.rename_axis(['批次','分组','动作','原因']).to_csv(folder/'买卖点汇总.csv', encoding='utf-8-sig')


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('var/research/windows/us-10y-available'))
    parser.add_argument('--batch', required=True)
    args = parser.parse_args()
    review(args.root, args.batch)


if __name__ == '__main__':
    main()
