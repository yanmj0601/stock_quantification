"""离线核对 SEC N-PORT 完整申报，输出 ETF 观察资料。禁止作为指数时点清单导入。"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
from itertools import groupby
import json
from pathlib import Path
import re
from typing import Any

from lxml import etree, html

SERIES = {"IVV": "S000004310", "IJH": "S000004307", "IJR": "S000004313"}
ROOT = Path("var/lab-history")
NS = "{http://www.sec.gov/edgar/nport}"
Position = tuple[str, Decimal]


def _position(title: str, shares: str) -> Position:
    # 不做模糊匹配，保留股类和公司后缀。只去掉附件注脚、标点和空白。
    title = re.sub(r"(?:\([a-z]\)\s*)+$", "", title)
    return re.sub(r"[^a-z0-9]", "", title.lower()), Decimal(shares.replace(",", ""))


def _schedule_lines(doc: html.HtmlElement) -> Iterator[tuple[str, str | None]]:
    # IJH、IJR 按表格排版，IVV 的明细则用若干绝对定位的文本块拼出一行。
    tables = doc.xpath("//tr")
    if tables:
        for tr in tables:
            cells = [" ".join(td.text_content().split()) for td in tr.xpath("./td")]
            cells = [cell for cell in cells if cell]
            if cells:
                yield cells[0], cells[1] if len(cells) > 1 else None
        return
    leaves = doc.xpath("//div[not(div)]")
    for bold, group in groupby(leaves, lambda el: "font-weight:bold" in el.get("style", "")):
        if bold:
            yield "".join(el.text_content() for el in group).removeprefix("Common Stocks"), None
            continue
        title = ""
        for el in group:
            text = el.text_content()
            if re.fullmatch(r"\.{3,}", text):
                shares = next(group, None)
                if shares is not None:
                    yield title, shares.text_content()
                title = ""
            elif title or not re.fullmatch(r"[\d,$.\s]+", text):
                title += text


def _industries(exhibit: bytes) -> dict[Position, list[str]]:
    candidates: dict[Position, list[str]] = defaultdict(list)
    doc = html.fromstring(exhibit, parser=html.HTMLParser(no_network=True, encoding="utf-8"))
    industry = None
    for title, shares in _schedule_lines(doc):
        if title.startswith(("Total Common Stocks", "Total Long-Term Investments", "Short-Term")):
            break
        if shares is None:
            match = re.fullmatch(r"(.+?)\s*(?:—\s*[\d.]+%|\(continued\))", title.strip())
            industry = match[1].strip() if match else None
        elif industry and re.fullmatch(r"[\d,]+", shares):
            candidates[_position(title, shares)].append(industry)
    return candidates


def inspect_filing(raw: bytes) -> dict[str, Any]:
    """核对 SEC 申报头、证券身份和附件行业，原始申报日期不等于可用日期。"""
    header, _, documents = raw.partition(b"</SEC-HEADER>")
    fields = header.decode("utf-8")

    def field(key: str) -> str:
        found = re.findall(r"^\s*" + re.escape(key) + r"[ \t]*(\S+)", fields, re.M)
        if len(found) != 1:
            raise ValueError(f"申报头缺少唯一字段 {key}")
        return found[0]

    accession = field("ACCESSION NUMBER:")
    fund = field("<CLASS-CONTRACT-TICKER-SYMBOL>")
    series = field("<SERIES-ID>")
    if (
        not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession)
        or field("CONFORMED SUBMISSION TYPE:") != "NPORT-P"
        or field("CENTRAL INDEX KEY:") != "0001100663"
        or SERIES.get(fund) != series
    ):
        raise ValueError("申报类型、基金或编号不符")
    report = date.fromisoformat(field("CONFORMED PERIOD OF REPORT:"))
    filed = date.fromisoformat(field("FILED AS OF DATE:"))
    accepted = datetime.strptime(field("<ACCEPTANCE-DATETIME>"), "%Y%m%d%H%M%S")
    xml = re.findall(rb"<XML>(.*?)</XML>", documents, re.S)
    exhibit = re.findall(rb"<TYPE>NPORT-EX\s.*?<TEXT>(.*?)</TEXT>", documents, re.S)
    if len(xml) != 1 or len(exhibit) != 1:
        raise ValueError("需要完整的 N-PORT 原文和唯一的 Part F 附件")
    try:
        root = etree.fromstring(
            xml[0].strip(), parser=etree.XMLParser(resolve_entities=False, no_network=True)
        )
    except etree.XMLSyntaxError as exc:
        raise ValueError("无法解析 N-PORT XML") from exc
    if (
        root.findtext(f".//{NS}seriesId") != series
        or root.findtext(f".//{NS}repPdDate") != report.isoformat()
        or filed < report or accepted.date() < report
    ):
        raise ValueError("基金身份或报告期不一致")

    positions = []
    for sec in root.findall(f".//{NS}invstOrSec"):
        if (
            sec.findtext(NS + "assetCat") != "EC"
            or sec.findtext(NS + "payoffProfile") != "Long"
            or sec.findtext(NS + "units") != "NS"
        ):
            continue
        title = sec.findtext(NS + "title") or ""
        key = _position(title, sec.findtext(NS + "balance") or "0")
        isin = sec.find(f"{NS}identifiers/{NS}isin")
        cusip = sec.findtext(NS + "cusip") or ""
        isin_code = isin.get("value", "") if isin is not None else ""
        positions.append((key, {
            "title": title,
            "cusip": cusip if re.fullmatch(r"[A-Z0-9]{9}", cusip) else None,
            "isin": isin_code if re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", isin_code) else None,
        }))
    if not positions:
        raise ValueError("缺少符合口径的普通股持仓")
    counts = Counter(key[0] for key, _ in positions)
    by_title: dict[str, list[str]] = defaultdict(list)
    candidates = _industries(exhibit[0])
    for key, labels in candidates.items():
        by_title[key[0]].extend(labels)
    for key, row in positions:
        matches = by_title.get(key[0], [])
        unique = key[0] and key[1] > 0 and counts[key[0]] == len(matches) == 1
        # 同名证券在 XML 和明细中的份数可能不一致，仅同名时另存为待核线索。
        row["industry"] = matches[0] if unique and key in candidates else None
        row["industry_candidate"] = matches[0] if unique and key not in candidates else None
    return {
        "source_type": "sec_nport_etf_holdings",
        "fund": fund,
        "series_id": series,
        "accession": accession,
        "url": f"https://www.sec.gov/Archives/edgar/data/1100663/{accession.replace('-', '')}/{accession}.txt",
        "sha256": sha256(raw).hexdigest(),
        "report_date": report.isoformat(),
        "filed_on": filed.isoformat(),
        "accepted_sec_local": accepted.isoformat(),
        "known_on": None,
        "matched_industries": sum(bool(x["industry"]) for _, x in positions),
        "name_only_candidates": sum(bool(x["industry_candidate"]) for _, x in positions),
        "equities": [row for _, row in positions],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="*", type=Path, help="EDGAR 完整申报文件 .txt")
    parser.add_argument("--output", type=Path, default=ROOT / "observations")
    args = parser.parse_args()
    files = args.files or sorted((ROOT / "edgar").glob("*/*.txt"))
    if not files:
        parser.error("找不到本地 EDGAR 完整申报文件")
    for file in files:
        report = inspect_filing(file.read_bytes())
        args.output.mkdir(parents=True, exist_ok=True)
        target = args.output / (report["accession"] + ".json")
        data = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        if target.exists() and target.read_text(encoding="utf-8") != data:
            parser.error(f"已有不同内容，请指定其他 --output 目录复核 {target}")
        if not target.exists():
            target.write_text(data, encoding="utf-8")
        print(report["fund"], report["report_date"], report["filed_on"],
              f'行业命中 {report["matched_industries"]}/{len(report["equities"])}',
              f'仅同名 {report["name_only_candidates"]}', target)


if __name__ == "__main__":
    main()
