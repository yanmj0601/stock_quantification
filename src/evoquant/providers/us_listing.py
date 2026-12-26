"""美股上市目录、全日停牌与 SEC 已生效公司行动。网络失败不表示证券消失。"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from html import unescape
import io
import json
import logging
import os
import re
from xml.etree import ElementTree

from curl_cffi.requests import Session

LOGGER = logging.getLogger(__name__)
NASDAQ = 'https://www.nasdaqtrader.com/'
SEC = 'https://www.sec.gov/'
Issuer = tuple[str, str, int]


@dataclass(frozen=True)
class Catalog:
    listed: set[str]
    issuers: dict[str, Issuer]
    halted: set[str]
    warnings: tuple[str, ...] = ()


def parse_directory(text: str, day: date) -> set[str]:
    # 目录尾行是文件生成时间。不同日期的名单不能拼接判断消失。
    lines = text.strip().splitlines()
    stamp = re.match(r'File Creation Time:\s*(\d{8})', lines[-1]) if lines else None
    if not stamp or datetime.strptime(stamp[1], '%m%d%Y').date() != day:
        raise ValueError('交易所目录缺尾行或交易日不符')
    rows = csv.DictReader(io.StringIO('\n'.join(lines[:-1])), delimiter='|')
    result = {
        (r.get('ACT Symbol') or r['Symbol']).strip().replace('.', '-')
        for r in rows if r['Test Issue'] == 'N'
    }
    if len(result) < 1000:
        raise ValueError('上市目录不完整')
    return result


def parse_halts(text: str, day: date) -> set[str]:
    root = ElementTree.fromstring(text)
    if root.find('channel') is None:
        raise ValueError('停牌信息格式无效')
    result = set()
    for item in root.findall('./channel/item'):
        row = {node.tag.split('}')[-1]: (node.text or '').strip() for node in item}
        start = datetime.strptime(row['HaltDate'], '%m/%d/%Y').date()
        resume = row.get('ResumptionDate')
        if resume and datetime.strptime(resume, '%m/%d/%Y').date() <= day:
            continue
        if start < day or (start == day and row['HaltTime'][:5] <= '09:30'):
            result.add(row['IssueSymbol'].replace('.', '-'))
    return result


def resolve_filing(symbol: str, cik: int, issuers: dict[str, Issuer], text: str,
                   removed: bool) -> tuple[str, tuple[str, ...]] | None:
    """只采信完成时的明确表述。并购后的对价股不作为原股票接续代码。"""
    text = ' '.join(unescape(re.sub(r'<[^>]+>', ' ', text)).split())
    text = re.sub('[“”"‘’]', '', text).upper()
    related = tuple(s for s, v in issuers.items() if v[2] == cik)
    if len(related) == 1 and not re.search(r'\b(MERGER|ACQUISITION|SPIN.OFF|CONVERSION|SPLIT)\b', text):
        target = related[0]
        if re.search(r'(?:TRADING|TICKER) SYMBOL (?:HAS |WAS )?CHANGED FROM '
                     + re.escape(symbol) + r' TO ' + re.escape(target) + r'(?![\w-]|\.\w)', text):
            return 'rename', (target,)
    if not removed:
        return None
    # 25-NSE 证明交易所撤牌，仍须有交割文件，且该主体不再有其他在市类别。
    if related:
        if re.search(r'COMPLETED (?:THE |ITS )?(?:SPIN-OFF|DISTRIBUTION)', text):
            return 'hold', related
        return None
    if not re.search(r'(?:COMPLETION ON [A-Z]+ [0-9]{1,2}, [0-9]{4}.{0,140}MERGER|MERGER (?:WAS |HAS BEEN )(?:COMPLETED|CONSUMMATED)|'
                     r'(?:COMPLETED|CONSUMMATED) (?:THE |ITS )(?:PREVIOUSLY ANNOUNCED )?(?:MERGER|ACQUISITION))', text):
        return None
    terms = re.search(r'(?:EACH SHARE|EACH OUTSTANDING SHARE).{0,1100}?CONVERTED INTO THE RIGHT TO RECEIVE (.{1,420})', text)
    if not terms:
        return None
    value = re.split(r'\. (?=[A-Z])', terms[1])[0]
    if re.search(r'\bSHARES? OF\b|\bEXCHANGE RATIO\b|\bSTOCK CONSIDERATION\b', value):
        return 'exchange', ()
    if re.search(r'\$[\d,.]+ (?:PER SHARE )?IN CASH', value) and not re.search(r'\b(?:PLUS|AND|OR)\b', value):
        return 'cash', ()
    return 'hold', ()


class USListingProvider:
    """对目录做完整性检查。异常时沿用已确认的事件，不做批量摘牌。"""

    @staticmethod
    def _read(url: str) -> str:
        headers = {}
        if 'sec.gov/' in url:
            headers['User-Agent'] = os.getenv('EVOQUANT_SEC_USER_AGENT', 'EvoQuant stock-quantification/0.2')
        with Session(impersonate='chrome', trust_env=False) as client:
            result = client.get(url, headers=headers, timeout=12)
            result.raise_for_status()
            return result.text.lstrip('\ufeff')

    def catalog(self, day: date) -> Catalog:
        alerts = []
        try:
            raw = self._read(NASDAQ + 'dynamic/SymDir/nasdaqtraded.txt')
            listed = parse_directory(raw, day)
            if len(listed) < 6000 or not {'AAPL','IBM'}.issubset(listed):
                raise ValueError('合并目录覆盖不足')
        except Exception:
            listed = set()
            for file in ('nasdaqlisted', 'otherlisted'):
                listed.update(parse_directory(self._read(NASDAQ + f'dynamic/SymDir/{file}.txt'), day))
            if not {'AAPL','IBM'}.issubset(listed):
                raise ValueError('交易所目录覆盖不足')
        raw = json.loads(self._read(SEC + 'files/company_tickers_exchange.json'))
        if raw['fields'] != ['cik','name','ticker','exchange'] or len(raw['data']) < 5000:
            raise ValueError('SEC 主体目录不完整')
        issuers = {ticker.replace('.', '-'): (name, exchange, int(cik))
                   for cik, name, ticker, exchange in raw['data'] if ticker and exchange}
        try:
            halted = parse_halts(self._read(NASDAQ + 'rss.aspx?feed=tradehalts'), day)
        except Exception as exc:
            LOGGER.warning('停牌信息不可用 market=US session=%s error=%s', day, type(exc).__name__)
            alerts.append('全日停牌清单暂不可用')
            halted = set()
        return Catalog(listed, issuers, halted, tuple(alerts))

    def filing(self, symbol: str, cik: int, catalog: Catalog, day: date) -> tuple | None:
        """按此前保存的 CIK 检查最近 45 天的正式申报，不读取第三方提供的任意链接。"""
        data = json.loads(self._read(f'https://data.sec.gov/submissions/CIK{cik:010d}.json'))
        if int(data['cik']) != cik:
            return None
        filings = data['filings']['recent']
        recent = []
        for i, form in enumerate(filings['form']):
            filed = date.fromisoformat(filings['filingDate'][i])
            if day-timedelta(days=45) <= filed <= day:
                recent.append((form, filed, i))
        removals = {filed for form, filed, _ in recent if form == '25-NSE'}
        for _, filed, i in [x for x in recent if x[0] == '8-K'][:2]:
            acc, doc = filings['accessionNumber'][i], filings['primaryDocument'][i]
            items = set(filings['items'][i].split(','))
            # 摘牌和交割证据须来自同一时间段。独立的撤牌申请可能只是转板。
            removed = ({'2.01', '3.01'} <= items and
                       any(abs((filed - other).days) <= 5 for other in removals))
            if not re.fullmatch(r'\d{10}-\d{2}-\d{6}', acc) or not re.fullmatch(r'[\w.-]+\.html?', doc):
                continue
            url = f"{SEC}Archives/edgar/data/{cik}/{acc.replace('-', '')}/{doc}"
            body = self._read(url)
            if not re.search(r'(?<![\w.-])'+re.escape(symbol)+r'(?![\w-])', body):
                continue
            # SEC 代码目录可能在 Form 25 后仍暂列原代码。
            listed = {s: row for s, row in catalog.issuers.items() if s != symbol}
            event = resolve_filing(symbol, cik, listed, body, removed)
            if event:
                effective = day
                if removed and event[0] != 'rename' and filed in removals and filings['reportDate'][i] == filed.isoformat():
                    effective = filed
                return (*event, url, effective)
        return None
