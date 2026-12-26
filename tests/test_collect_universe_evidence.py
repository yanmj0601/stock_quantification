from hashlib import sha256

import pytest

from tools.collect_universe_evidence import inspect_filing


EQUITY = """
<invstOrSec>
  <title>Test Co.</title><cusip>000000000</cusip>
  <identifiers><isin value="US0000000000"/></identifiers>
  <balance>2134.0000</balance><units>NS</units>
  <payoffProfile>Long</payoffProfile><assetCat>EC</assetCat>
</invstOrSec>"""
TABLE = """
<table>
<tr><td>Aerospace &amp; Defense — 2.5%</td></tr>
<tr><td>Test, Co.(a)</td><td>2,134</td><td>22,220</td></tr>
</table>"""
POSITIONED = """
<div style="font-weight:bold">Common Stocks</div>
<div style="font-weight:bold">Aerospace &amp; Defense — 2.5%</div>
<div>Test, </div><div>Co.</div><div>(b)</div><div>......</div>
<div>2,134</div><div>$</div><div>22,220</div>"""


def filing(exhibit=TABLE, extra=""):
    return f"""<SEC-DOCUMENT>0001752724-25-043800.txt
<SEC-HEADER>
<ACCEPTANCE-DATETIME>20250227121822
ACCESSION NUMBER: 0001752724-25-043800
CONFORMED SUBMISSION TYPE: NPORT-P
CONFORMED PERIOD OF REPORT: 20241231
FILED AS OF DATE: 20250227
CENTRAL INDEX KEY: 0001100663
<SERIES-ID>S000004310
<CLASS-CONTRACT-TICKER-SYMBOL>IVV
</SEC-HEADER>
<DOCUMENT>
<TYPE>NPORT-P
<XML>
<edgarSubmission xmlns="http://www.sec.gov/edgar/nport">
  <genInfo><seriesId>S000004310</seriesId><repPdDate>2024-12-31</repPdDate></genInfo>
  <invstOrSecs>{EQUITY}{extra}<invstOrSec><assetCat>STIV</assetCat></invstOrSec></invstOrSecs>
</edgarSubmission>
</XML>
</DOCUMENT>
<DOCUMENT>
<TYPE>NPORT-EX
<TEXT>{exhibit}</TEXT>
</DOCUMENT>
</SEC-DOCUMENT>""".encode()


@pytest.mark.parametrize("exhibit", [TABLE, POSITIONED])
def test_report_keeps_filing_dates_separate_and_only_links_exact_positions(exhibit):
    raw = filing(exhibit)
    result = inspect_filing(raw)
    assert result["source_type"] == "sec_nport_etf_holdings"
    assert result["fund"] == "IVV"
    assert result["sha256"] == sha256(raw).hexdigest()
    assert result["report_date"] == "2024-12-31"
    assert result["filed_on"] == "2025-02-27"
    assert result["known_on"] is None
    assert result["matched_industries"] == 1
    row, = result["equities"]
    assert row["cusip"] == "000000000"
    assert row["isin"] == "US0000000000"
    assert row["industry"] == "Aerospace & Defense"
    assert "listed_on" not in row and "symbol" not in row


@pytest.mark.parametrize("exhibit, extra", [
    (TABLE.replace("2,134", "2,133"), ""),
    (TABLE.replace("Test,", "Other,"), ""),
    (TABLE * 2, ""),
    (TABLE, EQUITY),
    ("<table></table>", ""),
])
def test_ambiguous_or_missing_industry_stays_unknown(exhibit, extra):
    result = inspect_filing(filing(exhibit, extra))
    assert result["matched_industries"] == 0
    assert all(x["industry"] is None for x in result["equities"])


@pytest.mark.parametrize("old, new", [
    (b"IVV", b"IJH"),
    (b"S000004310</seriesId>", b"S000004313</seriesId>"),
    (b"2024-12-31", b"2024-03-31"),
    (b"NPORT-P", b"N-CSR"),
    (b"0001100663", b"0000000000"),
    (b"20250227", b"20240227"),
    (b"</XML>", b""),
])
def test_wrong_fund_or_date_or_invalid_submission_fails(old, new):
    with pytest.raises(ValueError):
        inspect_filing(filing().replace(old, new))


def test_unique_name_only_is_preserved_for_review_and_never_promoted():
    result = inspect_filing(filing(TABLE.replace("2,134", "2,133")))
    row, = result["equities"]
    assert result["name_only_candidates"] == 1
    assert row["industry"] is None
    assert row["industry_candidate"] == "Aerospace & Defense"
    duplicate = inspect_filing(filing(TABLE + TABLE.replace("2,134", "2,135")))
    assert duplicate["name_only_candidates"] == 0
    assert duplicate["equities"][0]["industry_candidate"] is None


def test_non_identifiers_do_not_count_toward_coverage():
    raw = filing().replace(b"000000000</cusip>", b"N/A</cusip>").replace(b"US0000000000", b"N/A")
    row, = inspect_filing(raw)["equities"]
    assert row["cusip"] is None and row["isin"] is None


def test_cli_can_repeat_offline_but_preserves_conflicting_output(tmp_path, monkeypatch):
    import sys

    from tools.collect_universe_evidence import main

    raw = tmp_path / "filing.txt"
    raw.write_bytes(filing())
    monkeypatch.setattr(sys, "argv", ["collect", str(raw), "--output", str(tmp_path)])
    main()
    target = tmp_path / "0001752724-25-043800.json"
    saved = target.read_bytes()
    main()
    assert target.read_bytes() == saved
    raw.write_bytes(filing(TABLE.replace("Defense", "Engineering")))
    with pytest.raises(SystemExit):
        main()
    assert target.read_bytes() == saved
