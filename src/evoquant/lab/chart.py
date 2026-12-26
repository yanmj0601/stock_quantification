"""逐股图只叠加与训练归档一致的冻结日线，缺少原窗口时仍可按收盘价回放。"""
import csv
from functools import lru_cache
from pathlib import Path

from .data import snapshot


def _files(root: Path) -> tuple:
    paths = ['manifest.json', 'us-repaired.csv', 'vix-research.csv', 'etf-benchmarks.csv']
    stats = ((root / 'inputs' / name).stat() for name in paths)
    return tuple((s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns) for s in stats)


@lru_cache(maxsize=2)
def _identity(root: Path, files: tuple) -> str:
    return snapshot(root)


def training_candles(root: Path, identity: str, symbol: str, curve: list[dict]) -> list[list]:
    """旧归档只存收盘价。校验输入指纹后按代码读一股，再逐日核对缺线和收盘。"""
    if not identity:
        return []
    try:
        files = _files(root)
        if _identity(root, files) != identity:
            return []
        expected = {r['session']: r['close'] for r in curve}
        rows = {}
        with (root / 'inputs' / 'us-repaired.csv').open('rb') as stream:
            fields = next(csv.reader([stream.readline().decode('utf-8-sig')]))
            prefix = (symbol + ',').encode()
            lines = (line.decode() for line in stream if line.startswith(prefix))
            for row in csv.DictReader(lines, fieldnames=fields):
                day = row['session']
                if day in expected and float(row['volume']) > 0:
                    rows[day] = [day, *(float(row[k]) for k in ('open', 'high', 'low', 'close'))]
        if files != _files(root) or {d: bar[-1] for d, bar in rows.items()} != {
                d: c for d, c in expected.items() if c is not None}:
            return []
        return [rows[day] for day in expected if day in rows]
    except (OSError, ValueError, KeyError, TypeError, csv.Error, StopIteration):
        return []
