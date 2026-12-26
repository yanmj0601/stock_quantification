"""按冻结目标复算逐股净值与单边成本敏感性，事后复核不产生新信号。"""
from argparse import ArgumentParser
import json
from pathlib import Path

import numpy as np
import pandas as pd

from evoquant.research.frozen import read_frozen
from evoquant.research.inputs import save
from evoquant.research.registry import batch_path, read_manifest
from evoquant.services.timing_benchmarks import curve_metrics
from evoquant.services.timing_experiment import Account


def reprice(opening: np.ndarray, close: np.ndarray, volume: np.ndarray, orders: dict,
            forced: dict, fee: float, capital: float = 1.) -> np.ndarray:
    """缺口和零量日撤单、冻结估值，末日仅对可交易股票结算。"""
    curve = np.full((len(opening)+1, opening.shape[1]), float(capital))
    cash = curve[0].copy()
    qty, last = np.zeros_like(cash), np.zeros_like(cash)

    def trade(j: int, price: float, target: float) -> None:
        account = Account(float(cash[j]), float(qty[j]))
        account.rebalance(float(price), target, fee)
        cash[j], qty[j] = account.cash, account.quantity

    for i, prices in enumerate(opening):
        live = np.isfinite(prices) & np.isfinite(close[i]) & (volume[i] > 0)
        for j, weight in orders.get(i, ()):
            if live[j]:
                trade(j, prices[j], weight)
        last[live] = close[i, live]
        for j in forced.get(i, ()):
            if live[j]:
                trade(j, last[j], 0.)
        curve[i+1] = cash + qty*last
    return curve


def check(root: Path, batches: list[str]) -> None:
    m = read_manifest(root)
    days = m['session_dates']
    indices = {day: i for i, day in enumerate(days)}
    prices = pd.read_csv(root/'inputs/us-repaired.csv', keep_default_na=False, float_precision="round_trip",
                         usecols=['symbol','session','open','close','volume'], dtype={'symbol': str})
    table = prices.set_index(['session','symbol'])
    panels = [table[key].unstack().reindex(days) for key in ('open','close','volume')]
    del prices, table
    for batch in batches:
        folder = batch_path(root, batch)
        _, _, report = read_frozen(folder, m)
        result = {}
        for block in report['blocks']:
            phase = block['phase']
            symbols = block['symbols']
            if block['session_dates'] != days or list(symbols) != m['symbol_split'][phase]:
                raise ValueError('未按冻结日期或分组回放')
            matrices = [panel[list(symbols)].to_numpy(dtype=float) for panel in panels]
            orders, forced = {}, {}
            for j, row in enumerate(symbols.values()):
                for p in row['points']:
                    i = indices[p['session']]
                    if p['forced']:
                        forced.setdefault(i, []).append(j)
                    else:
                        orders.setdefault(i, []).append((j, p['target_weight']))
            result[phase] = {}
            for label, cost in [('original', 0.), ('slippage_5bp', .0005), ('slippage_15bp', .0015)]:
                eq = reprice(*matrices, orders, forced, m['fee_rate']+cost, m['initial_cash'])
                if not cost and not np.array_equal(eq.T, [row['equity'] for row in symbols.values()]):
                    raise ValueError('原价复算与逐股逐日净值不符')
                result[phase][label] = curve_metrics((eq.mean(axis=1)/m['initial_cash']).tolist())
        path = folder/'execution-costs.json'
        if not path.exists() or json.loads(path.read_bytes()) != result:
            save(path, result)
        del report, block, symbols


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('var/research/windows/us-10y-available'))
    parser.add_argument('--batches', nargs='+', required=True)
    args = parser.parse_args()
    check(args.root, args.batches)


if __name__ == '__main__':
    main()
