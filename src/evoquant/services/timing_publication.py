"""按文件版本缓存机器人快照，预索引可加速每日信号和单股历史读取。"""
from collections.abc import Iterator, Mapping
from functools import lru_cache
from hashlib import file_digest, sha256
import json
import mmap
from os import environ
from pathlib import Path
import re

from evoquant.research.inputs import fingerprint, save
from evoquant.services.robot_quality import robot_state


def publication_path() -> Path:
    return Path(environ.get('EVOQUANT_TIMING_PUBLICATION', 'var/research/published.json'))


def publication_index_path(path: Path) -> Path:
    return path.with_name(f'.{path.name}.timing-index-v1.json')


def _signature(path: Path) -> tuple[int, ...]:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return ()
    attrs = stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size
    if stat.st_size <= 1_048_576:
        return (*attrs, int.from_bytes(sha256(path.read_bytes()).digest(), 'big'))
    return attrs


def _signal(item: dict | None, day: str) -> str | None:
    if item and item['candles'] and item['candles'][-1][0] == day:
        return robot_state(item['points'], day)
    return None


def publication_signal(snapshot: dict | None, symbol: str, day: str) -> str | None:
    """每日信号按发布日取已计算状态，不解码全市场数百万根日线。"""
    if not snapshot:
        return None
    history = snapshot['history']
    if isinstance(history, _History) and day == snapshot['as_of_date']:
        return history.signal(symbol)
    return _signal(history.get(symbol), day)


def daily_summary(snapshot: dict | None, expected_day: str) -> tuple[dict, dict[str, str | None]]:
    """先确认市场和收盘日。保留可回放的代码，过期时不沿用信号。"""
    published = snapshot if snapshot and snapshot.get('market') == 'US' and snapshot.get('publication_id') else {}
    current = bool(expected_day and published.get('as_of_date') == expected_day
                   and not published.get('signals_unavailable'))
    meta = dict(market='US', as_of_date=published.get('as_of_date'), expected_date=expected_day,
                stale=not current, name=published.get('name'), publication_id=published.get('publication_id'))
    if published.get('mode') == 'locked_simulation':
        meta.update({k: published[k] for k in ('mode', 'study_id', 'version', 'training_end')})
    return meta, {symbol: publication_signal(published, symbol, expected_day) if current else None
                  for symbol in published.get('history', {})}


def last_fill(item: dict) -> dict[str, str] | None:
    """最近一笔模拟成交，不把收盘触发或区间结算当作买卖。"""
    for point in reversed(item['points']):
        if point['kind'] == 'fill' and not point.get('forced'):
            return dict(session=point['session'], side=point['side'])
    return None


def publication_last_fill(snapshot: dict, symbol: str) -> dict[str, str] | None:
    history = snapshot['history']
    if isinstance(history, _History):
        return history.last_trade(symbol)
    return last_fill(history[symbol])


class _History(Mapping[str, dict]):
    """映射绑定已校验的文件，原子更换快照后在途请求仍读取原版本。"""

    def __init__(self, source: mmap.mmap, entries: dict):
        self._source = source
        self._entries = entries
        self._last_trades: dict[str, dict[str, str] | None] = {}

    def last_trade(self, symbol: str) -> dict[str, str] | None:
        # 仅解析当前页，缓存随快照一起失效，不长期保留整只股票的日线。
        if symbol not in self._last_trades:
            self._last_trades[symbol] = last_fill(self[symbol])
        return self._last_trades[symbol]

    def __len__(self) -> int:
        return len(self._entries)

    def __iter__(self) -> Iterator[str]:
        return iter(self._entries)

    def __contains__(self, symbol: object) -> bool:
        return symbol in self._entries

    def __getitem__(self, symbol: str) -> dict:
        start, end, _ = self._entries[symbol]
        return json.loads(self._source[start:end])

    def signal(self, symbol: str) -> str | None:
        return self._entries[symbol][2] if symbol in self else None


def _parse_entries(text: str) -> tuple[dict, dict]:
    """按 JSON 值的实际边界取字节区间，中文、转义字符和换行均不改变读取结果。"""
    match = re.search(r'"history"\s*:\s*\{', text)
    if not match:
        raise ValueError('快照缺少历史对象')
    whitespace = re.compile(r'\s*')
    decoder = json.JSONDecoder()
    offset = match.end()
    byte_offset = len(text[:offset].encode())
    entries = {}
    last = {}
    while True:
        pos = whitespace.match(text, offset).end()
        if text[pos] == '}':
            break
        if entries:
            if text[pos] != ',':
                raise ValueError('快照缺少条目分隔符')
            pos = whitespace.match(text, pos + 1).end()
        symbol, pos = decoder.raw_decode(text, pos)
        pos = whitespace.match(text, pos).end()
        if text[pos] != ':' or not isinstance(symbol, str) or symbol in entries:
            raise ValueError('快照股票代码无效或重复')
        start = whitespace.match(text, pos + 1).end()
        row, end = decoder.raw_decode(text, start)
        first_byte = byte_offset + len(text[offset:start].encode())
        byte_offset = first_byte + len(text[start:end].encode())
        entries[symbol] = [first_byte, byte_offset]
        # 只保留计算末日交易状态所需的字段。
        last[symbol] = dict(candles=row['candles'][-1:], points=row['points'])
        offset = end
    meta = json.loads(text[:match.end()] + text[pos:])
    if meta.pop('history', None) != {}:
        raise ValueError('快照顶层历史对象不唯一')
    for symbol, item in last.items():
        entries[symbol].append(_signal(item, meta['as_of_date']))
    return meta, entries


def build_publication_index(path: Path | None = None) -> int:
    path = path or publication_path()
    before = _signature(path)
    if not before:
        return 0
    raw = path.read_bytes()
    identity = sha256(raw).hexdigest()
    text = raw.decode('utf-8')
    del raw
    meta, entries = _parse_entries(text)
    if before != _signature(path):
        raise ValueError('预索引时快照已改变')
    value = dict(source=identity, meta=meta, entries=entries)
    save(publication_index_path(path), dict(value=value, checksum=fingerprint(value)), replace=True)
    return len(entries)


def read_publication() -> dict | None:
    path = publication_path()
    signature = _signature(path)
    if not signature:
        return None
    return _read_snapshot(path, signature, _signature(publication_index_path(path)))


@lru_cache(maxsize=1)
def _read_snapshot(path: Path, signature: tuple, index_signature: tuple) -> dict:
    if index_signature:
        try:
            index = json.loads(publication_index_path(path).read_bytes())
            value = index['value']
            if fingerprint(value) == index['checksum']:
                with path.open('rb') as stream:
                    if file_digest(stream, 'sha256').hexdigest() == value['source']:
                        source = mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ)
                        return dict(value['meta'], history=_History(source, value['entries']))
        except (KeyError, TypeError, ValueError, OSError):
            # 只读目录上的缓存可能过期或损坏，原始发布文件始终是权威数据。
            return _full_snapshot(path)
    return _full_snapshot(path)


def _full_snapshot(path: Path) -> dict:
    with path.open(encoding='utf-8') as stream:
        return json.load(stream)
