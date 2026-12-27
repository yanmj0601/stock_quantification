"""Nasdaq 公布的历史日线。保留原返回口径，不能作为未复权门槛价。"""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import json
import re
from urllib.parse import urlencode

from evoquant.providers.us_listing import USListingProvider

ArchiveRow = tuple[str, Decimal, Decimal, Decimal, Decimal, int]


def _price(value: object) -> Decimal:
    number = Decimal(str(value).replace('$', '').replace(',', ''))
    if not number.is_finite() or number <= 0:
        raise ValueError('报价缺失')
    return number


def parse_history(symbol: str, data: dict) -> list[ArchiveRow]:
    """验证返回的证券和分页。价格无效时留缺口，拒绝同日多值。"""
    name = (data.get('symbol') or '').replace('/', '-').replace('.', '-')
    rows = (data.get('tradesTable') or {}).get('rows')
    if name != symbol or not isinstance(rows, list) or not rows:
        raise ValueError('未返回对应证券的日线')
    if int(data.get('totalRecords') or 0) != len(rows):
        raise ValueError('日线响应不完整')
    found = set()
    result = []
    for row in rows:
        session = datetime.strptime(row['date'], '%m/%d/%Y').date().isoformat()
        if session in found:
            raise ValueError('日线日期重复')
        found.add(session)
        try:
            o, h, low, c = (_price(row[k]) for k in ('open', 'high', 'low', 'close'))
            volume = int(str(row['volume']).replace(',', ''))
        except (InvalidOperation, ValueError, KeyError):
            continue
        if low <= min(o, c) and h >= max(o, c) and 0 <= volume < 2**63:
            result.append((session, o, h, low, c, volume))
    return sorted(result)


def fetch_history(symbol: str, start: date, end: date) -> list[ArchiveRow]:
    if not re.fullmatch(r'[A-Z0-9]+(?:-[A-Z0-9]+)?', symbol):
        raise ValueError('代码无效')
    params = urlencode(dict(assetclass='stocks', fromdate=start, todate=end, limit=3000, offset=0))
    ticker = symbol.replace('-', '.')
    raw = USListingProvider._read(f'https://api.nasdaq.com/api/quote/{ticker}/historical?{params}')
    return parse_history(symbol, json.loads(raw).get('data') or {})
