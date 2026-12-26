"""把同一份 N-PORT 申报中已筛出的行业候选与逐股估值交叉核对，仅输出研究证据。"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from itertools import groupby
import json
from pathlib import Path
import re

from lxml import etree, html

if __package__:
    from .collect_universe_evidence import NS, ROOT, _position, inspect_filing
else:
    from collect_universe_evidence import NS, ROOT, _position, inspect_filing


def _amount_rows(doc: html.HtmlElement) -> Iterator[tuple[str, str, str]]:
    """保留每行的金额，不跨表格行或版面分组寻找丢失的数字。"""
    tables = doc.xpath('//tr')
    if tables:
        for tr in tables:
            cells = [' '.join(td.text_content().split()) for td in tr.xpath('./td')]
            cells = [v for v in cells if v]
            if len(cells) == 3:
                yield cells[0], cells[1], cells[2]
        return
    leaves = doc.xpath('//div[not(div)]')
    for bold, group in groupby(leaves, lambda el: 'font-weight:bold' in el.get('style', '')):
        if bold:
            continue
        # IVV 用点线分隔名称与股数，货币符号可能独占一个文本块。
        parts = (el.text_content() for el in group)
        title = ''
        for part in parts:
            if re.fullmatch(r'\.{3,}', part):
                shares = next(parts, '')
                value = next(parts, '')
                if value == '$':
                    value = next(parts, '')
                yield title, shares, value
                title = ''
            elif title or not re.fullmatch(r'[\d,$.\s]+', part):
                title += part


def _values(raw: bytes, report_date: str) -> dict[str, list[tuple[Decimal, Decimal]]]:
    exhibit = re.findall(rb'<TYPE>NPORT-EX\s.*?<TEXT>(.*?)</TEXT>', raw, re.S)[0]
    doc = html.fromstring(exhibit, parser=html.HTMLParser(no_network=True, encoding='utf-8'))
    day = date.fromisoformat(report_date)
    months = 'January February March April May June July August September October November December'.split()
    expected = f'{months[day.month - 1]} {day.day}, {day.year}'
    heading = ' '.join(doc.text_content().split())[:160]
    if not re.search(r'Schedule of Investments \(unaudited\)\s*' + re.escape(expected), heading):
        raise ValueError('持仓明细日期与申报不符或标题无法识别')
    result = defaultdict(list)
    number = r'(?:\d+|\d{1,3}(?:,\d{3})+)'
    for title, shares, value in _amount_rows(doc):
        amount = value.removeprefix('$').strip()
        if re.fullmatch(number, shares) and re.fullmatch(number, amount):
            name, qty = _position(title, shares)
            result[name].append((qty, Decimal(amount.replace(',', ''))))
    return result


def audit_filing(raw: bytes) -> dict:
    """保留原申报身份和原名称筛选条件，股数不符的行只能获得附加佐证。"""
    report = inspect_filing(raw)
    amounts = _values(raw, report['report_date'])
    xml = re.findall(rb'<XML>(.*?)</XML>', raw, re.S)[0]
    root = etree.fromstring(xml.strip(), parser=etree.XMLParser(resolve_entities=False, no_network=True))
    positions = (sec for sec in root.findall(f'.//{NS}invstOrSec')
                 if sec.findtext(NS + 'assetCat') == 'EC' and sec.findtext(NS + 'units') == 'NS'
                 and sec.findtext(NS + 'payoffProfile') == 'Long')
    rows = []
    for sec, row in zip(positions, report['equities'], strict=True):
        if sec.findtext(NS + 'title', '') != row['title']:
            raise ValueError('申报明细顺序不一致')
        industry = row['industry'] or row['industry_candidate']
        item = dict(title=row['title'], isin=row['isin'], industry_candidate=industry,
                    grade='unmatched' if not industry else 'unavailable', amount_gap_usd=None)
        rows.append(item)
        name, shares = _position(row['title'], sec.findtext(NS + 'balance') or '0')
        value = sec.findtext(NS + 'valUSD') or ''
        if (not industry or not row['isin'] or len(amounts[name]) != 1
                or sec.findtext(NS + 'curCd') != 'USD' or not re.fullmatch(r'\d+(?:\.\d+)?', value)):
            continue
        exhibit_shares, amount = amounts[name][0]
        if min(shares, Decimal(value), exhibit_shares, amount) <= 0:
            continue
        # 附件金额按整美元显示。判断时交叉相乘，无须先把单价四舍五入到美分。
        diff = abs(Decimal(value) * exhibit_shares - amount * shares)
        item['amount_gap_usd'] = format((diff / shares).normalize(), 'f')
        if diff * 2 > shares:
            item['grade'] = 'outside_rounding'
        elif exhibit_shares == shares:
            item['grade'] = 'shares_and_unit_value'
        else:
            item['grade'] = 'name_and_unit_value'
    fields = ('accession', 'report_date', 'filed_on', 'known_on', 'fund', 'sha256', 'url')
    return dict(**{k: report[k] for k in fields}, observations=rows, research_only=True,
                counts=dict(Counter(r['grade'] for r in rows)))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('files', nargs='*', type=Path)
    args = parser.parse_args()
    files = args.files or sorted((ROOT / 'edgar').glob('*/*.txt'))
    if not files:
        parser.error('缺少本地完整申报文件')
    reports = [audit_filing(p.read_bytes()) for p in files]
    if len({r['accession'] for r in reports}) != len(reports):
        parser.error('申报编号重复')
    counts = Counter()
    for report in reports:
        counts.update(report['counts'])
    print(json.dumps(dict(counts=dict(counts), reports=reports), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
