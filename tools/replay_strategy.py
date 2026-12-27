"""离线核对日线模拟，不订阅行情、不写账户，也不自动发布结果。"""
from argparse import ArgumentParser
from datetime import date
from pathlib import Path

from evoquant.services.paper_inputs import frozen_rows
from evoquant.services.paper_replay import replay, verify_account
from evoquant.storage import PostgreSQLStore, dumps, loads
from evoquant.strategies import CATALOG


def main(argv: list[str] | None = None) -> int:
    parser = ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    check = commands.add_parser('verify')
    check.add_argument('strategy')
    freeze = commands.add_parser('freeze', help='从仓库只读导出已收盘的固定标的日线，包含预热日期')
    freeze.add_argument('strategy', choices=sorted(CATALOG))
    freeze.add_argument('--start', required=True, type=date.fromisoformat)
    freeze.add_argument('--end', required=True, type=date.fromisoformat)
    freeze.add_argument('--output', required=True, type=Path)
    run = commands.add_parser('replay')
    run.add_argument('strategy', choices=sorted(CATALOG))
    run.add_argument('--input', required=True, type=Path)
    run.add_argument('--output', required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.action == 'freeze':
            store = PostgreSQLStore(read_only=True)
            try:
                rows = frozen_rows(store, CATALOG[args.strategy], args.start, args.end)
            finally:
                store.close()
            args.output.parent.mkdir(parents=True, exist_ok=True)
            with args.output.open('x', encoding='utf-8') as stream:
                for row in rows:
                    stream.write(dumps(row) + '\n')
            print(dumps(dict(strategy=args.strategy, sessions=len(rows),
                             start=rows[0]['session'], end=rows[-1]['session'])))
            return 0
        if args.action == 'verify':
            store = PostgreSQLStore(read_only=True)
            try:
                verdict = verify_account(store, args.strategy)
            finally:
                store.close()
            print(dumps(verdict))
            return int(verdict['status'] != 'matched')
        spec = CATALOG[args.strategy]
        with args.input.open(encoding='utf-8') as stream:
            days = list(replay(spec, (loads(line) for line in stream if line.strip())))
        fills = [f for d in days for f in d['fills']]
        results = dict(metrics={'成交笔数': len(fills),
                                '累计费用': round(sum(f['fee'] for f in fills), 2)},
                       curve=[{k: d[k] for k in ('session', 'equity', 'benchmark')} for d in days],
                       examples=[dict(日期=f['session'], 股票=f['symbol'], 方向=f['side'],
                                      数量=f['quantity'], 价格=f['price'], 费用=f['fee'],
                                      原因=f['reason']) for f in fills[:30]])
        args.output.mkdir(parents=True, exist_ok=False)
        (args.output/'results.json').write_text(dumps(results))
        (args.output/'ledger.jsonl').write_text(''.join(dumps(d)+'\n' for d in days))
        print(dumps(results['metrics']))
        return 0
    except (KeyError, ValueError, RuntimeError, TypeError, OSError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    raise SystemExit(main())
