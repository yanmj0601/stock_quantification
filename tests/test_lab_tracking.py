"""追加模拟目标时只认冻结报告的实际收盘日。"""
import json
from datetime import datetime, timezone

import pytest

from evoquant.lab.artifacts import archive
from evoquant.lab.control import Journal, Proposal, Ticket
from evoquant.lab.tracking import track

NOW = datetime(2025, 1, 10, 22, tzinfo=timezone.utc)


def make(log, *, name="demo", line="portfolio", day="2025-01-10", protocol=None,
         target=.25, snapshot="source", qualified=True, plan_day=None):
    log.create(Ticket(id=name, track=line, objective="人工跟踪", title=name, budget=1), snapshot)
    if protocol:
        with log.edit(name) as s:
            s["protocol"] = protocol
    version = log.start(name, Proposal(hypothesis="跟踪收盘目标", formula="close"))
    weights = {"A": target}
    report = dict(curve=[dict(session=day)])
    if line == "portfolio":
        report["plans"] = [dict(session=plan_day or day, action="rebalance", weights=weights)]
    else:
        report.update(latest_targets={**weights, "B": None}, symbols=["A", "B"])
    artifact = archive(log.folder(name) / version, report, None, None)
    log.finish(name, version, dict(annual=.1), dict(annual=.05),
               [] if qualified else ["未达标"], "试验", artifact)
    return version


def test_saved_once_and_corrections_are_additive(tmp_path):
    log = Journal(tmp_path)
    make(log)
    original = log.raw("demo")
    first = track(log, "demo", now=NOW)
    assert first["targets"] == {"A": .25}
    assert first["action"] == "rebalance"
    assert first["session"] == "2025-01-10"
    assert first["mode"] == "shadow"
    assert track(log, "demo", now=NOW.replace(hour=23)) == first
    make(log, name="corrected", target=.5, snapshot="new")
    with pytest.raises(ValueError, match="更正"):
        track(log, "corrected", now=NOW)
    revised = track(log, "corrected", now=NOW.replace(hour=23), correction="迟到行情")
    assert revised["first_at"] == first["recorded_at"] != revised["recorded_at"]
    assert revised["revision"] == 2
    assert revised["targets"] == {"A": .5}
    events = list((tmp_path / "tracking").rglob("*.json"))
    assert len(events) == 2
    assert first in [json.loads(p.read_text()) for p in events]
    assert log.raw("demo") == original
    assert not (tmp_path / "private").exists()


def test_historical_reports_are_replay_only_and_missing_signals_stay_missing(tmp_path):
    log = Journal(tmp_path)
    version = make(log, day="2025-01-05", line="timing")
    with pytest.raises(ValueError, match="过期"):
        track(log, "demo", now=NOW)
    # 2025-01-05 为周日，不能当作实际交易日。
    with pytest.raises(ValueError, match="交易日"):
        track(log, "demo", version=version, now=NOW)
    version = make(log, name="previous", line="timing", day="2025-01-08")
    replay = track(log, "previous", version=version, now=NOW)
    assert replay["mode"] == "replay"
    assert replay["targets"] == {"A": .25, "B": None}
    assert replay["session"] == "2025-01-08"


def test_replay_cannot_accept_unclosed_day_tampered_data_or_stale_plan(tmp_path):
    log = Journal(tmp_path)
    version = make(log, qualified=False)
    with pytest.raises(RuntimeError, match="锁定"):
        track(log, "demo", now=NOW)
    with pytest.raises(ValueError, match="收盘"):
        track(log, "demo", version=version, now=NOW.replace(hour=18))
    assert track(log, "demo", version=version, now=NOW)["mode"] == "replay"
    (log.folder("demo") / version / "report.gz").write_bytes(b"tamper")
    with pytest.raises(RuntimeError, match="校验"):
        track(log, "demo", version=version, now=NOW)
    make(log, name="bad", plan_day="2025-01-08")
    with pytest.raises(ValueError, match="末日"):
        track(log, "bad", now=NOW)
    make(log, name="bad-target", target=1.25)
    with pytest.raises(ValueError, match="权重"):
        track(log, "bad-target", now=NOW)


def test_same_formula_new_engine_is_a_distinct_tracking_series(tmp_path):
    log = Journal(tmp_path)
    make(log)
    first = track(log, "demo", now=NOW)
    make(log, name="next", target=.45, protocol="new-engine")
    second = track(log, "next", now=NOW)
    assert second["model"] != first["model"]
    assert second["revision"] == first["revision"] == 1
