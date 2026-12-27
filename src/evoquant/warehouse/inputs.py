"""研究快照的读取、校验与原子落盘。"""
import csv
from dataclasses import dataclass
import re
from datetime import date
from hashlib import file_digest, sha256
import json
from math import isfinite
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

DEFAULT_ROOT = Path('var/research/windows/us-10y-available')


@dataclass(frozen=True)
class DailyBar:
    session: date
    open: float
    high: float
    low: float
    close: float
    volume: float = 0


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


def batch_path(root: Path, name: str) -> Path:
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}', name) or name in ('archive', 'inputs'):
        raise ValueError('批次名无效')
    path = root/name
    if path.is_symlink():
        raise ValueError('批次目录不能是符号链接')
    return path


def read_manifest(root: Path) -> dict:
    base = root/'inputs'
    data = json.loads((base/'manifest.json').read_bytes())
    for key, name in [('data_sha256', 'us-repaired.csv'), ('vix_sha256', 'vix-research.csv')]:
        if digest(base/name) != data[key]:
            raise ValueError(f'{name} 与冻结摘要不一致')
    split = data['symbol_split']
    names = split['train'] + split['validation']
    if not split['train'] or not split['validation'] or len(set(names)) != len(names):
        raise ValueError('训练验证组必须非空、互斥且无重复')
    sessions = data['session_dates']
    if not sessions or sessions != sorted(set(sessions)):
        raise ValueError('交易日不唯一或未排序')
    return data
