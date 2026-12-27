"""生成训练股的逐段核查清单，只读冻结窗口，禁止将备份或事后证据回填到交易。"""
import argparse
from collections import Counter
import csv
from datetime import date
import gzip
from hashlib import sha256
import json
import logging
from math import isfinite
from pathlib import Path
import re
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, HttpUrl, TypeAdapter

from evoquant.warehouse.inputs import DEFAULT_ROOT
from evoquant.warehouse.inputs import fingerprint, save
from evoquant.warehouse.inputs import read_manifest

LOGGER = logging.getLogger(__name__)
ACTIONS = {
    'overnight': ('P0', '核对前后证券身份、复权因子、公司行动与复牌价格'),
    'intraday': ('P0', '核对日内开收盘、价格单位及证券身份'),
    'early_end': ('P0', '查停牌、退市、改码或并购，对照最后交易日与结算依据'),
    'internal_gap': ('P1', '查原始成交记录和停牌公告，核对前后复权口径'),
    'zero_volume': ('P1', '核查停牌、零成交或供应商占位，不视为可成交'),
    'late_start': ('P2', '先核上市日、证券身份与数据可得日，再判断是否缺失'),
}


class TerminalEvent(BaseModel):
    """仅使用事件核查所需字段，不消费对价、换股比或接续证券的行情。"""
    model_config = ConfigDict(strict=True)
    symbol: str
    status: Literal['confirmed', 'unknown']
    kind: Literal['cash', 'stock', 'mixed', 'rename', 'other', 'unknown']
    last_quote_on: date | None = None
    known_on: date | None = None
    effective_on: date | None = None
    source: HttpUrl | None = None


def _event_status(event: TerminalEvent, last: str, end: str) -> dict:
    if event.last_quote_on and event.last_quote_on.isoformat() != last:
        review = 'last_quote_mismatch'
    elif (event.status != 'confirmed' or event.kind == 'unknown' or not event.source
          or not event.last_quote_on or not event.effective_on or not event.known_on):
        review = 'unverified'
    elif max(event.effective_on, event.known_on) > date.fromisoformat(end):
        review = 'outside_window'
    elif event.effective_on < event.last_quote_on:
        review = 'date_conflict'
    else:
        review = 'ready_for_review'
    return dict(review=review, **event.model_dump(mode='json'))


def _training_prices(source: Path, days: list[str], symbols: list[str]) -> np.ndarray:
    # 先对混合文件做字节级代码过滤，只有训练股行才解析价格与成交量。
    codes = {symbol.encode(): i for i, symbol in enumerate(symbols)}
    index = {day: i for i, day in enumerate(days)}
    data = np.full((len(symbols), len(days), 3), np.nan)
    with source.open('rb') as stream:
        header = next(csv.reader([stream.readline().decode('utf-8-sig')]))
        if header != ['symbol', 'session', 'open', 'high', 'low', 'close', 'volume']:
            raise ValueError('冻结行情列不符')
        rows = (line.decode() for line in stream if line.partition(b',')[0].strip(b'"') in codes)
        for symbol, day, *values in csv.reader(rows):
            if day not in index:
                raise ValueError(f'{symbol} 交易日超出清单')
            opening, high, low, close, volume = map(float, values)
            if not (0 < low <= min(opening, close) <= max(opening, close) <= high
                    and isfinite(high) and 0 <= volume and isfinite(volume)):
                raise ValueError(f'{symbol} {day} 行情无效')
            i, j = codes[symbol.encode()], index[day]
            if isfinite(data[i, j, 0]):
                raise ValueError(f'{symbol} {day} 行情重复')
            data[i, j] = opening, close, volume
    return data


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    bounds = np.flatnonzero(np.diff(np.r_[False, mask, False])).reshape(-1, 2)
    return [(int(a), int(b)) for a, b in bounds]


def _issues(symbol: str, days: list[str], bars: np.ndarray, meta: dict, event: TerminalEvent | None) -> list[dict]:
    opening, close, volume = bars.T
    quoted = np.isfinite(volume)
    spans = [[days[x], days[y - 1]] for x, y in _runs(quoted)]
    first, last = np.flatnonzero(quoted)[[0, -1]] if spans else (-1, -1)
    if (not spans or spans != meta['spans'] or quoted.sum() != meta['sessions']
            or days[first] != meta['first'] or days[last] != meta['last']
            or last - first + 1 - quoted.sum() != meta['missing_inside']):
        raise ValueError(f'{symbol} 覆盖范围与原始文件不一致')
    rows = []
    live = np.flatnonzero(volume > 0)
    for flag, missing in [(~quoted, True), (volume == 0, False)]:
        for x, y in _runs(flag):
            kind = 'zero_volume'
            if missing:
                kind = 'late_start' if x == 0 else 'early_end' if y == len(days) else 'internal_gap'
            row = dict(kind=kind, start=days[x], end=days[y - 1], sessions=y-x)
            if kind == 'early_end':
                row.update(last_quote_on=days[last], last_trade_on=days[live[-1]] if len(live) else None)
                row['evidence'] = _event_status(event, days[last], days[-1]) if event else dict(review='no_record')
            rows.append(row)

    # 开盘跳变包含缺口恢复日。日内价格异常单列，不将正常波动直接判定为脏数据。
    for kind, starts, ends, ratio in (
        ('overnight', live[:-1], live[1:], opening[live[1:]] / close[live[:-1]]),
        ('intraday', live, live, close[live] / opening[live]),
    ):
        for j in np.flatnonzero((ratio > 3) | (ratio < 1/3)):
            x, y = starts[j], ends[j]
            rows.append(dict(kind=kind, start=days[x], end=days[y], skipped_sessions=max(0, int(y-x-1)),
                             ratio=float(ratio[j])))
    for row in rows:
        priority, action = ACTIONS[row['kind']]
        row.update(symbol=symbol, priority=priority, action=action)
    return rows


def _backup_rows(folder: Path, symbol: str, sessions: dict[str, str], *,
                 reference: dict[str, tuple[float, float]] | None = None) -> tuple[list[dict], list[dict]]:
    # 只读取显式目录中的单股备份。原始行情和文件的摘要用于追溯，不生成任何替换指令。
    candidates, checks = [], []
    for ext in ('.json.gz', '.gz', '.json'):
        path = folder / (symbol + ext)
        if not path.is_file() or path.is_symlink():
            continue
        raw = path.read_bytes()
        file_hash = sha256(raw).hexdigest()
        data = json.loads(gzip.decompress(raw) if ext.endswith('.gz') else raw)
        bars = data['bars'] if isinstance(data, dict) else data
        used = set()
        overlaps = {}
        tails = Counter()
        for row in bars:
            day = row['session']
            if day not in sessions and (not reference or day not in reference):
                continue
            if row['symbol'] != symbol or row['market'] != 'US' or day in used:
                raise ValueError(f'{symbol} {day} 备份标的或日期不唯一')
            used.add(day)
            if (row.get('adjusted') not in (True, 1) or row.get('suspended') not in (False, 0)
                    or not row.get('source')):
                continue
            values = [row.get(k) for k in ('open', 'high', 'low', 'close', 'volume')]
            if not all(type(x) in (float, int) and isfinite(x) for x in values):
                continue
            opening, high, low, close, volume = values
            if not 0 < low <= min(opening, close) <= max(opening, close) <= high or volume <= 0:
                continue
            source = row['source']
            if reference and day in reference:
                base_close, base_volume = reference[day]
                overlaps.setdefault(source, []).append((day, base_close / close, volume == base_volume))
                continue
            if reference is not None and sessions[day] == 'early_end':
                tails[source] += 1
            candidates.append(dict(symbol=symbol, session=day, kind=sessions[day], source=source,
                                   backup=folder.name, file=path.name, file_sha256=file_hash,
                                   status='verify_identity_and_adjustment'))
        # 按文件及来源分开核对最近 20 个共同有量日。价比变化不能用单个最新比例掩盖。
        for source, count in sorted(tails.items()):
            common = sorted(overlaps.get(source, []))[-20:]
            ratios = [r[1] for r in common]
            checks.append(dict(symbol=symbol, backup=folder.name, file=path.name, file_sha256=file_hash,
                               source=source, candidate_sessions=count, common_sessions=len(common),
                               first=common[0][0] if common else None, last=common[-1][0] if common else None,
                               min_close_ratio=min(ratios, default=None), max_close_ratio=max(ratios, default=None),
                               equal_volume_sessions=sum(int(r[2]) for r in common)))
    return candidates, checks


def build(window: Path, *, backups: list[Path] | None = None, events: Path | None = None,
          compare_tail: bool = False) -> dict:
    """仅将同一训练组和同一窗口内的资料放入待核清单。"""
    manifest = read_manifest(window)
    days, symbols = manifest['session_dates'], manifest['symbol_split']['train']
    if (manifest['market'] != 'US' or any(date.fromisoformat(day).isoformat() != day for day in days)
            or any(not re.fullmatch(r'[A-Z0-9][A-Z0-9.-]{0,29}', s) for s in symbols)):
        raise ValueError('美股代码或日历不合规')
    folders = sorted(set(backups or []))
    if any(not folder.is_dir() for folder in folders):
        raise ValueError('本地备份目录不存在')
    evidence = {}
    event_hash = None
    if events:
        raw_events = events.read_bytes()
        event_hash = sha256(raw_events).hexdigest()
        for event in TypeAdapter(list[TerminalEvent]).validate_json(raw_events):
            if event.symbol not in symbols or event.symbol in evidence:
                raise ValueError('事件代码重复或不在训练组')
            evidence[event.symbol] = event

    prices = _training_prices(window / 'inputs/us-repaired.csv', days, symbols)
    queue, candidates, checks = [], [], []
    index = {d: i for i, d in enumerate(days)}
    for symbol, bars in zip(symbols, prices, strict=True):
        issues = _issues(symbol, days, bars, manifest['coverage'][symbol], evidence.get(symbol))
        queue.extend(issues)
        sessions = {day: row['kind'] for row in issues if 'sessions' in row
                    for day in days[index[row['start']]:index[row['end']] + 1]}
        if sessions:
            reference = None
            if compare_tail and 'early_end' in sessions.values():
                reference = {days[i]: (float(bars[i, 1]), float(bars[i, 2])) for i in np.flatnonzero(bars[:, 2] > 0)}
            for folder in folders:
                matched, comparisons = _backup_rows(folder, symbol, sessions, reference=reference)
                candidates.extend(matched)
                checks.extend(comparisons)
    queue.sort(key=lambda e: (e['priority'], e['symbol'], e['start'], e['kind']))
    by_kind = {}
    for kind in ACTIONS:
        rows = [r for r in queue if r['kind'] == kind]
        matched = {(c['symbol'], c['session']) for c in candidates if c['kind'] == kind}
        by_kind[kind] = dict(segments=len(rows), symbols=len({r['symbol'] for r in rows}),
                             sessions=sum(r.get('sessions', 0) for r in rows), candidate_sessions=len(matched))
    summary = dict(stocks=len(symbols), sessions=len(days), quoted=int(np.isfinite(prices[:, :, 2]).sum()),
                   tradable=int((prices[:, :, 2] > 0).sum()), issues=by_kind,
                   candidate_sessions=sum(row['candidate_sessions'] for row in by_kind.values()),
                   terminal=Counter(r['evidence']['review'] for r in queue if 'evidence' in r))
    report = dict(window=[days[0], days[-1]], manifest=fingerprint(manifest), prices=manifest['data_sha256'],
                  events=event_hash, summary=summary, queue=queue, candidates=candidates)
    if compare_tail:
        report['backup_checks'] = checks
    return report


def write_queue(path: Path, report: dict) -> None:
    """允许幂等复查，拒绝用新证据覆盖原有结果。"""
    if path.exists():
        if path.read_bytes() != json.dumps(report, ensure_ascii=False, allow_nan=False).encode():
            raise ValueError('已有不同清单，请使用新的输出路径')
    else:
        save(path, report)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--window', type=Path, default=DEFAULT_ROOT)
    parser.add_argument('--backup', type=Path, action='append', help='单股 JSON 或 GZIP 备份目录，可重复')
    parser.add_argument('--events', type=Path, help='仅用于提前终止核对的事件 JSON 文件')
    parser.add_argument('--output', type=Path, help='只写新文件，允许复查内容相同的报告')
    parser.add_argument('--audit-history', action='store_true', help='输出历史资料缺口报告，不改写修复队列')
    parser.add_argument('--history', type=Path, help='本地历史成分和行业完整快照 JSONL')
    parser.add_argument('--index-changes', type=Path, help='单股指数增删公告 JSON，不替代完整快照')
    parser.add_argument('--quote-checks', type=Path, help='提前结束后同代码的正成交量旁证，仅供排查')
    parser.add_argument('--settlements', type=Path, help='独立到账证明 JSON，不直接结算')
    args = parser.parse_args()
    if not args.audit_history and any((args.history, args.index_changes, args.settlements, args.quote_checks)):
        parser.error('历史资料核验需要 --audit-history')
    if args.settlements and not args.events:
        parser.error('到账记录须与 --events 一并核验')
    report = build(args.window, backups=args.backup, events=args.events, compare_tail=args.audit_history)
    if args.audit_history:
        from evoquant.warehouse.history_gaps import audit_history

        report = audit_history(read_manifest(args.window), report, history=args.history, events=args.events,
                               index_changes=args.index_changes, settlements=args.settlements,
                               quote_checks=args.quote_checks)
        output = args.output or Path('var/lab-data/history-gaps.json')
        summary = dict(matched_sessions=report['history']['matched_sessions'],
                       changes=report['index_changes']['in_window'], events=report['event_counts'],
                       settlements=report['settlement_counts'], follow_up=report['follow_up_counts'])
    else:
        output = args.output or Path('var/lab-data/repair-queue.json')
        summary = report['summary']
    write_queue(output, report)
    LOGGER.info('已生成 %s，%s', output, json.dumps(summary, ensure_ascii=False))
