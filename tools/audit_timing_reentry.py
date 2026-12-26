"""仅在单股训练回放完成后，核对卖飞、回补价差和账户损益。"""
import argparse
from collections import defaultdict
from dataclasses import dataclass
import json
from math import isclose
from pathlib import Path
from statistics import fmean, median
from zipfile import ZipFile

import numpy as np

from evoquant.lab.artifacts import read_round
from evoquant.lab.control import Journal, key
from evoquant.lab.data import DEFAULT_ROOT, Panel, load, reference, snapshot
from evoquant.lab.runner import FEE
from evoquant.lab.timing import ACTIONS, folds, simulate
from evoquant.research.inputs import digest
from evoquant.services.timing_experiment import Account

STOP_REASONS = {'入场风险止损', '硬止损'}


@dataclass(frozen=True, slots=True)
class Pair:
    symbol: str
    sold: str
    bought: str
    days: int
    change: float
    cost: float
    share_coverage: float
    jump: bool


@dataclass(frozen=True, slots=True)
class Sale:
    weight: float
    missed: bool | None
    shortfall: float | None
    pair: Pair | None
    interrupted: bool


def _pairs(rows: list[Sale]) -> dict:
    pairs = [r.pair for r in rows if r.pair is not None]
    stable = [p.cost for p in pairs if not p.jump]
    largest = max((p for p in pairs if p.jump), key=lambda p: abs(p.change), default=None)
    return {
        'count': len(pairs),
        'next_day': sum(p.days == 1 for p in pairs),
        'by_fifth_close': sum(p.days <= 4 for p in pairs),
        'interrupted': sum(r.interrupted for r in rows),
        'median_days': median(p.days for p in pairs) if pairs else None,
        'full_recoveries': sum(isclose(p.share_coverage, 1.) for p in pairs),
        'median_share_coverage': median(p.share_coverage for p in pairs) if pairs else None,
        'median_price_change': median(p.change for p in pairs) if pairs else None,
        'median_cost': median(p.cost for p in pairs) if pairs else None,
        'mean_cost': fmean(p.cost for p in pairs) if pairs else None,
        'jump_pairs': len(pairs) - len(stable),
        'mean_cost_without_jumps': fmean(stable) if stable else None,
        'largest_jump_pair': dict(symbol=largest.symbol, sold=largest.sold, bought=largest.bought,
                                  change=largest.change) if largest else None,
    }


def _pair(account: Account, symbol: str, sale: dict, buy: dict, sold: float,
          rate: float, days: int, jump: bool) -> Pair:
    # 按紧接着的实际成交复算净买入数量，不能把少量回补等同于恢复原持仓。
    before_buy = Account(account.cash, account.quantity)
    bought, _ = before_buy.rebalance(buy['price'], buy['weight'], rate)
    ratio = buy['price'] / sale['price']
    return Pair(symbol, sale['session'], buy['session'], days, ratio - 1,
                ratio * (1 + rate) - (1 - rate), min(1., bought / sold), jump)


def _sales(rows: list[Sale]) -> dict:
    valid = [r for r in rows if r.missed is not None]
    missed = [r for r in valid if r.missed]
    weight = sum(r.weight for r in valid)
    return {
        'count': len(rows),
        'eligible': len(valid),
        'missed_count': len(missed),
        'missed_rate': len(missed) / len(valid) if valid else None,
        'weighted_missed_rate': sum(r.weight for r in missed) / weight if weight else None,
        'mean_shortfall_5': fmean(r.shortfall for r in valid) if valid else None,
        'missed_mean_shortfall_5': fmean(r.shortfall for r in missed) if missed else None,
        'missed_positive_shortfalls': sum(r.shortfall > 0 for r in missed),
        'rebuy': _pairs(rows),
        'missed_rebuy': _pairs(missed),
    }


def analyze(panel: Panel, fills: list[list[dict]], equity: np.ndarray, rate: float) -> dict:
    """逐次比较原仓不动与实际交易。滚动观察窗可重叠，损益差不得累加。"""
    days, symbols = panel.close.index, panel.close.columns
    if (len(symbols) != len(fills) or not len(symbols) or equity.shape != panel.close.shape
            or not np.isfinite(equity).all() or not (0 <= rate < 1)):
        raise ValueError('训练账户数量、曲线或成本不符')
    by_type = defaultdict(list)
    fees = dict.fromkeys(ACTIONS, 0.)
    counts = dict.fromkeys(ACTIONS, 0)
    number = {day: i for i, day in enumerate(days)}
    ends = {i: b for a, b in folds(days) for i in range(a, b)}
    for j, (symbol, transactions) in enumerate(zip(symbols, fills, strict=True)):
        close, opening = panel.close.values[:, j], panel.open.values[:, j]
        missing = np.cumsum(~np.isfinite(close))
        # 仅对回补价差做敏感性核验，保留并注明全部原始异常。
        overnight = opening[1:] / close[:-1]
        intraday = close / opening
        jumps = np.cumsum(np.r_[False, (overnight > 3) | (overnight < 1 / 3)])
        jumps += np.r_[0, np.cumsum((intraday[:-1] > 3) | (intraday[:-1] < 1 / 3))]
        account = Account(1.)
        last = -1
        for k, tx in enumerate(transactions):
            i = number.get(tx['session'], -1)
            price, action = tx['price'], tx['action']
            if i <= last or not isclose(opening[i], price):
                raise ValueError('成交日期或价格不符')
            last = i
            before = account.value(price)
            quantity = account.quantity
            # 先保存不做任何交易、按第五日收盘估值的账户，再重放这次及以后成交。
            fifth = i + 4
            complete = fifth < ends[i] and missing[fifth] == missing[i]
            hold = account.value(close[fifth]) if complete else None
            delta, charge = account.rebalance(price, tx['weight'], rate)
            expected = ('建仓' if not quantity else '清仓' if not account.quantity
                        else '加仓' if delta > 0 else '减仓')
            if action != expected or not delta:
                raise ValueError('成交方向与持股变化不符')
            if (not isclose(charge, tx['fee'], abs_tol=1e-10)
                    or not isclose(account.value(close[i]), equity[i, j], abs_tol=1e-9)):
                raise ValueError('成交费用或账户净值与报告不符')
            fees[action] += charge / len(symbols)
            counts[action] += 1
            if action not in ('清仓', '减仓'):
                continue
            pair = None
            interrupted = False
            # 只配对紧邻的实际买入，避免多次卖出把后续一笔建仓重复计算。
            if k + 1 < len(transactions) and transactions[k + 1]['action'] in ('建仓', '加仓'):
                buy = transactions[k + 1]
                b = number.get(buy['session'], -1)
                if b <= i:
                    raise ValueError('回补成交日期不符')
                if b < ends[i] and missing[b] == missing[i]:
                    pair = _pair(account, symbol, tx, buy, -delta, rate, b - i, bool(jumps[b] != jumps[i]))
                else:
                    interrupted = True
            sale = Sale(abs(delta) * price / before,
                        bool(close[fifth] / price - 1 >= .03) if complete else None,
                        float((hold - equity[fifth, j]) / before) if complete else None,
                        pair, interrupted)
            by_type[ACTIONS[action]].append(sale)
            by_type['all_sales'].append(sale)
            if action == '清仓':
                by_type['stop' if tx.get('reason') in STOP_REASONS else 'other_exit'].append(sale)
    result = {g: _sales(by_type[g]) for g in ('exit', 'stop', 'other_exit', 'reduce', 'all_sales')}
    return dict(counts=counts, fees=fees, **result)


def _archived(log: Journal, name: str, version: str, panel: Panel, report: dict) -> dict:
    folder = log.folder(name) / key(version)
    archive = folder / 'stocks.zip'
    # read_round 已校验清单与主报告。逐股文件只计算一次摘要。
    if digest(archive) != json.loads((folder / 'hashes.json').read_bytes())['stocks.zip']:
        raise ValueError('逐股归档摘要不符')
    if (report['symbols'] != panel.close.columns.tolist()
            or [x['session'] for x in report['curve']] != panel.close.index.tolist()):
        raise ValueError('训练股或交易日不一致')
    fills = []
    equity = np.empty(panel.close.shape)
    with ZipFile(archive) as source:
        for j in range(len(report['symbols'])):
            fills.append(json.loads(source.read(f'{j}.json')))
            series = np.frombuffer(source.read(f'{j}.bin'), dtype='<f8').reshape(-1, 3)
            if not np.array_equal(series[:, 2], panel.close.values[:, j], equal_nan=True):
                raise ValueError('训练收盘价与归档不一致')
            equity[:, j] = series[:, 0]
    return analyze(panel, fills, equity, FEE)


def _baseline(root: Path, panel: Panel) -> dict:
    reasons: dict[tuple[str, str], str] = {}
    signals = reference(panel, root, exit_reasons=reasons)
    sim = simulate(panel, signals, FEE, sparse=True)
    # 仅标注已实际清仓的交易，不能把缺线撤单算作退出。
    for symbol, rows in zip(panel.close.columns, sim.fills, strict=True):
        for tx in rows:
            if tx['action'] == '清仓':
                tx['reason'] = reasons[symbol, tx['signal_date']]
    return analyze(panel, sim.fills, sim.equity, FEE)


def audit(log: Journal, name: str, version: str, root: Path = DEFAULT_ROOT) -> dict:
    state = log.raw(name)
    if state['track'] != 'timing' or state['snapshot'] != snapshot(root):
        raise ValueError('仅支持与当前冻结行情一致的单股研究')
    report = read_round(log, name, version)
    if (report['snapshot'] != state['snapshot'] or report['version'] != version
            or report['engine'] != state['protocol']):
        raise ValueError('研究元数据或协议不匹配')
    panel = load(root)
    candidate = _archived(log, name, version, panel, report)
    baseline = _baseline(root, panel)
    for result, metrics in ((candidate, report['metrics']), (baseline, report['baseline'])):
        if (result['exit']['missed_rate'] != metrics.get('missed_rate')
                or not isclose(sum(result['fees'].values()), metrics['cost'], abs_tol=1e-10)):
            raise ValueError('卖飞率或费用与原报告不匹配')
    return dict(study=name, version=version, snapshot=state['snapshot'], rate=FEE,
                symbols=len(panel.close.columns), sessions=len(panel.close.index),
                baseline=baseline, candidate=candidate)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--study', default='codex-exit-pilot')
    parser.add_argument('--version', default='5f6d129e8191e15d0af7')
    parser.add_argument('--root', type=Path, default=DEFAULT_ROOT)
    args = parser.parse_args()
    result = audit(Journal(), args.study, args.version, args.root)
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
