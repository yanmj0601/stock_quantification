"""校验、归档或导出有来源的历史成分与行业清单。"""
import argparse
import csv
import logging
import os
from pathlib import Path

import pandas as pd

from evoquant.domain import Market
from evoquant.warehouse.universe import load_history, read_snapshots
from evoquant.services.universe_history import export_history, import_history
from evoquant.storage import PostgreSQLStore


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('check', 'import', 'export'))
    parser.add_argument('path', type=Path, help='UTF-8 完整快照 JSONL 文件')
    parser.add_argument('--market', choices=('US', 'CN'), default='US')
    parser.add_argument('--observations', action='store_true', help='只导出线上观测，不用于正式研究')
    parser.add_argument('--window', type=Path, help='检查冻结窗口的训练股票覆盖度')
    parser.add_argument('--coverage', type=Path, help='逐日覆盖度 CSV，必须指定新文件')
    args = parser.parse_args()
    if (args.window and args.action != 'check') or (args.coverage and not args.window):
        parser.error('覆盖检查需要 check --window')
    if args.observations and args.action != 'export':
        parser.error('--observations 仅适用于 export')
    market = Market(args.market)
    if args.window:
        from evoquant.warehouse.inputs import read_manifest

        manifest = read_manifest(args.window)
        if manifest['market'] != market.value:
            parser.error('冻结市场与清单不符')
        coverage = []
        load_history(args.path, pd.Index(manifest['session_dates']),
                     pd.Index(manifest['symbol_split']['train']), market=market.value, coverage=coverage)
        if args.coverage:
            with args.coverage.open('x', newline='', encoding='utf-8') as output:
                writer = csv.DictWriter(output, fieldnames=list(coverage[0]))
                writer.writeheader()
                writer.writerows(coverage)
        logging.getLogger(__name__).info(
            '%s 核验 %d 个交易日，训练名单最低覆盖 %.2f%%，最少行业数 %d',
            market.value, len(coverage), 100 * min(r['coverage'] for r in coverage),
            min(r['sectors'] for r in coverage))
        return
    if args.action == 'check':
        count = sum(1 for _ in read_snapshots(args.path, market.value))
    else:
        if not os.getenv('EVOQUANT_DB_URL'):
            parser.error('导入和导出前请加载项目数据库配置')
        store = PostgreSQLStore()
        try:
            if args.action == 'import':
                count = import_history(store, args.path, market)
            else:
                count = export_history(store, args.path, market, observations=args.observations)
        finally:
            store.close()
    logging.getLogger(__name__).info('%s %s 处理 %d 份快照', market.value, args.action, count)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(message)s')
    main()
