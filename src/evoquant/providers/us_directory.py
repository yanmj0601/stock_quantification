"""用交易所合并目录定范围，SEC 核主体，稳定证券编号区分同公司股类。"""
import csv
from dataclasses import dataclass
from datetime import date
import io
import json
import logging
import re

from evoquant.providers.us_listing import NASDAQ, SEC, USListingProvider, parse_directory

LOGGER = logging.getLogger(__name__)
# Sharadar 官方公开的免费代码表样例入口，无需用户凭据。
REFERENCE = 'https://api.sharadar.com/v1.0/data/tickers?api_key=test-api-key&format=csv&limit=100000'
SECONDARY = 'https://api.nasdaq.com/api/screener/stocks?tableonly=true&limit=25000&offset=0&download=true'


@dataclass(frozen=True)
class Candidate:
    symbol: str
    name: str
    cik: str
    security_id: str
    listed_on: str | None
    problem: str = ''
    category: str = ''
    exchange: str = ''


def _symbol(value: str) -> str:
    return value.strip().replace('.', '-').replace('/', '-')


def _stock(title: str, ref: dict) -> bool:
    if ref.get('siccode') == '6770' or re.search(
        r'\b(acquisition|warrants?|spac|ETF|ETN|preferred|preference)\b|blank check|special purpose|corporate units|equity units',
        title, re.I
    ):
        return False
    if 'ADR Common Stock' in ref.get('category', '') or 'American Depositary' in title:
        return True
    return not re.search(r'\b(?:units?|rights?|notes?|debentures?)\b|limited partnership|limited partner\b|L\.P\.|\bLP\b',
                         title, re.I)


def candidates(day: date, directory: str, reference: str, issuers: dict) -> list[Candidate]:
    listed = parse_directory(directory, day)
    if len(listed) < 10000 or not {'IBM', 'AAPL', 'BRK-B'} <= listed:
        raise ValueError('合并目录不完整')
    if issuers['fields'] != ['cik', 'name', 'ticker', 'exchange'] or len(issuers['data']) < 5000:
        raise ValueError('SEC 主体目录不完整')
    sec = {_symbol(t): str(c) for c, _, t, e in issuers['data'] if t and e and e != 'OTC'}
    master = {}
    funds = set()
    for ref in csv.DictReader(io.StringIO(reference)):
        if ref['isdelisted'] != 'N' or ref['exchange'] == 'OTC':
            continue
        if ref['table'] == 'stocks':
            master[_symbol(ref['ticker'])] = ref
        elif ref['table'] == 'funds':
            funds.add(_symbol(ref['ticker']))
    if len(master) < 5000 or not {'IBM', 'AAPL', 'BRK-B'} <= master.keys():
        raise ValueError('证券类型表不完整')
    result = []
    for row in csv.DictReader(io.StringIO(directory), delimiter='|'):
        if row['Test Issue'] != 'N' or row['ETF'] != 'N':
            continue
        symbol, title = _symbol(row['Symbol']), row['Security Name']
        ref = master.get(symbol, {})
        category = ref.get('category', '')
        if ref and 'Common Stock' not in category or not _stock(title, ref):
            continue
        if symbol in funds and not ref:
            continue
        if not ref and not re.search(r'common|ordinary|depositary|shares of beneficial interest|REIT', title, re.I):
            continue
        if not re.fullmatch(r'[A-Z0-9]+(?:-[A-Z0-9]+)?', symbol):
            continue
        match = re.search(r'CIK=(\d+)', ref.get('secfilings', ''), re.I)
        prior = str(int(match[1])) if match else ''
        cik = sec.get(symbol) or prior
        key = ref.get('permaticker')
        listed_on = ref.get('firstpricedate') or None
        problem = ''
        if not key or not cik or not listed_on:
            problem = '证券身份或起始日待核'
        elif prior and prior != cik:
            problem = '主体映射不一致'
        elif date.fromisoformat(listed_on) > day:
            problem = '起始日晚于目标日'
        result.append(Candidate(symbol, ref.get('name') or title, cik,
                                f'sharadar:{key}' if key else '', listed_on, problem,
                                category, row['Listing Exchange']))
    if len(result) < 4500 or len({r.symbol for r in result}) != len(result):
        raise ValueError('候选规模异常或目录重复')
    return result


def fetch_directory(day: date) -> list[Candidate]:
    read = USListingProvider._read
    return candidates(day, read(NASDAQ + 'dynamic/SymDir/nasdaqtraded.txt'),
                      read(REFERENCE), json.loads(read(SEC + 'files/company_tickers_exchange.json')))


def secondary_caps() -> dict[str, str]:
    """筛选器无可靠交易日字段，只作为跨门槛复核提示。"""
    try:
        rows = json.loads(USListingProvider._read(SECONDARY))['data']['rows']
        return {_symbol(r['symbol']): r.get('marketCap') for r in rows}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        LOGGER.warning('美股市值旁证不可用 provider=nasdaq error=%s', type(exc).__name__)
        return {}
