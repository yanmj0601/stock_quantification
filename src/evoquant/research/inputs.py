"""研究快照的读取、校验与原子落盘。"""
import csv
from datetime import date
from hashlib import file_digest, sha256
import json
from math import isfinite
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from evoquant.services.timing_experiment import DailyBar


def digest(path: Path) -> str:
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def fingerprint(value: object) -> str:
    return sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def save(path: Path, value: dict, *, replace: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(value, allow_nan=False, ensure_ascii=False).encode()
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        stream.write(raw)
    tmp = Path(stream.name)
    try:
        if replace:
            tmp.replace(path)
        else:
            os.link(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def load_bars(path: Path) -> dict[str, dict[date, DailyBar]]:
    bars: dict[str, dict[date, DailyBar]] = {}
    with path.open(encoding='utf-8-sig', newline='') as stream:
        for row in csv.DictReader(stream):
            session = date.fromisoformat(row['session'])
            prices = tuple(float(row[field]) for field in ('open', 'high', 'low', 'close'))
            opening, high, low, close = prices
            symbol = row['symbol'].strip().upper()
            volume = float(row.get('volume') or 0)
            if (not symbol or not all(isfinite(price) for price in prices)
                    or not 0 < low <= min(opening, close) <= max(opening, close) <= high
                    or not isfinite(volume) or volume < 0):
                raise ValueError(f'{symbol} {session} 行情无效')
            rows = bars.setdefault(symbol, {})
            if session in rows:
                raise ValueError(f'{symbol} {session} 日线重复')
            rows[session] = DailyBar(session, *prices, volume)
    return bars


def load_vix(path: Path) -> dict:
    with path.open(encoding='utf-8-sig') as stream:
        rows = list(csv.DictReader(stream))
    values = {date.fromisoformat(r['session']): float(r['close']) for r in rows}
    if len(rows) != len(values) or not all(isfinite(v) and v > 0 for v in values.values()):
        raise ValueError('VIX日期重复或收盘无效')
    return values


