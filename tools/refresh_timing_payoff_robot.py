"""只读获取最新复权行情，预览并按快照标识显式发布 States 87。"""
import argparse
from collections import defaultdict
from collections.abc import Iterable
from contextlib import closing
from datetime import date
import logging
import os
from pathlib import Path

import psycopg2

from evoquant.domain import Market, utc_now
from evoquant.research.robot import Rules
from evoquant.research.inputs import load_bars, load_vix, save
from evoquant.research.quotes import checked_prices
from evoquant.research.registry import read_manifest, version
from evoquant.research.release import promote_preview, snapshot
from evoquant.services.kline_completeness import latest_completed_session, market_sessions
from evoquant.services.timing_experiment import DailyBar


def validated_bars(rows: Iterable[tuple], dates: list[str]) -> dict:
    index = {day: i for i, day in enumerate(dates)}
    bars = defaultdict(dict)
    for symbol, stamp, o, h, low, c, v, _ in checked_prices(rows, index):
        day = date.fromisoformat(stamp)
        bars[symbol][day] = DailyBar(day, o, h, low, c, v)
    last = date.fromisoformat(dates[-1])
    if not any(last in rows and rows[last].volume > 0 for rows in bars.values()):
        raise ValueError('最新收盘行情尚未就绪')
    return dict(bars)


def live_bars(split: dict, dates: list[str]) -> dict:
    included = [symbol for symbols in split.values() for symbol in symbols]
    with closing(psycopg2.connect(os.environ['EVOQUANT_DB_URL'], connect_timeout=10)) as db:
        db.set_session(readonly=True, isolation_level='REPEATABLE READ')
        with db.cursor(name='release_window') as cur:
            cur.itersize = 25000
            cur.execute("""SELECT symbol, session, open, high, low, close, volume, source
                           FROM market_bars WHERE market='US' AND symbol=ANY(%s)
                           AND adjusted=1 AND suspended=0 AND session=ANY(%s)
                           ORDER BY symbol,session""", (included, dates))
            return validated_bars(cur, dates)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('var/research/windows/us-10y-available'))
    parser.add_argument('--vix', type=Path, help='补充冻结窗口之后的 VIX')
    parser.add_argument('--frozen', action='store_true', help='仅按冻结行情预览')
    parser.add_argument('--publish', action='store_true', help='显式替换默认机器人，默认只生成预览')
    parser.add_argument('--preview-id', help='核对过的发布预览标识，与 --publish 一起使用')
    args = parser.parse_args()
    if args.publish != bool(args.preview_id):
        parser.error('--publish 和 --preview-id 必须一起使用')
    if args.publish and args.vix:
        parser.error('补充 VIX 请在生成预览时传入')
    logging.basicConfig(level=logging.INFO)
    manifest = read_manifest(args.root)
    if manifest['market'] != 'US':
        parser.error('仅支持美股行情')
    rules = Rules()
    if args.frozen and (args.publish or args.vix):
        parser.error('冻结回放只用于预览，不接受补充数据和发布')
    preview = args.root / 'preview.json'
    if args.publish:
        session = latest_completed_session(Market.US, utc_now())
        if session is None:
            parser.error('无法确认最近已收盘交易日')
        publication = Path(os.environ.get('EVOQUANT_TIMING_PUBLICATION', 'var/research/published.json'))
        try:
            result = promote_preview(
                preview, publication, preview_id=args.preview_id, version=version(rules),
                session=session.isoformat(),
                symbols={symbol for group in manifest['symbol_split'].values() for symbol in group})
        except (ValueError, RuntimeError) as exc:
            parser.error(str(exc))
        log_coverage(publication, result)
        return

    vix = load_vix(args.root/'inputs/vix-research.csv')
    if args.frozen:
        days = list(map(date.fromisoformat, manifest['session_dates']))
        bars = load_bars(args.root/'inputs/us-repaired.csv')
    else:
        days = market_sessions(Market.US, date.fromisoformat(manifest['session_dates'][0]), utc_now())
        if args.vix:
            limit = max(vix)
            vix.update({d: v for d, v in load_vix(args.vix).items() if d > limit})
        bars = live_bars(manifest['symbol_split'], [d.isoformat() for d in days])
    result = snapshot(days, bars, vix, manifest, rules, 'States 87')
    out = args.root / 'frozen-preview.json' if args.frozen else preview
    save(out, result, replace=True)
    log_coverage(out, result)


def log_coverage(path: Path, snapshot: dict) -> None:
    day = snapshot['as_of_date']
    history = snapshot['history']
    current = sum(bool(row['candles'] and row['candles'][-1][0] == day) for row in history.values())
    logging.info('%s 截至 %s，历史覆盖 %d，同日覆盖 %d，快照标识 %s',
                 path, day, len(history), current, snapshot['publication_id'])


if __name__ == '__main__':
    main()
