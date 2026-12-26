"""两条线的收盘目标留痕，使用独立目录。历史回放不会生成当日信号。"""
from datetime import date, datetime, timedelta, timezone
import json

from evoquant.domain import Market, utc_now
from evoquant.research.inputs import fingerprint, save
from evoquant.services.kline_completeness import latest_completed_session, market_sessions

from .artifacts import read_round
from .control import Journal, key, lock


def _targets(track: str, report: dict, session: str) -> tuple[str, dict]:
    if track == "portfolio":
        plans = report.get("plans", [])
        if not plans or plans[-1]["session"] != session:
            raise ValueError("组合意图与末日不匹配")
        targets = plans[-1]["weights"]
        action = plans[-1]["action"]
        if action not in {"rebalance", "hold"}:
            raise ValueError("组合动作无效")
    else:
        targets = report.get("latest_targets")
        if not targets or sorted(targets) != sorted(report["symbols"]):
            raise ValueError("缺少完整的末日目标，请重新生成研究报告")
        action = "targets"
    for weight in targets.values():
        if weight is None and track == "timing":
            continue
        if type(weight) not in (float, int) or not 0 <= weight <= 1:
            raise ValueError("目标权重越界")
    if track == "portfolio" and sum(targets.values()) > 1 + 1e-9:
        raise ValueError("组合总权重越界")
    return action, targets


def track(log: Journal, name: str, *, version: str | None = None,
          correction: str = "", now: datetime | None = None) -> dict:
    """省略版本时只跟踪已锁定的最新收盘。指定版本一律隔离为历史回放。"""
    state = log.raw(name)
    mode = "replay" if version is not None else "shadow"
    if version is None:
        if state["status"] != "locked" or not state["selected"]:
            raise RuntimeError("当日模拟只接收已锁定的研究候选")
        version = state["selected"]
    report = read_round(log, name, key(version))
    row = next(r for r in state["rounds"] if r["version"] == version)
    for field, expected in (("snapshot", state["snapshot"]), ("version", version),
                            ("engine", state.get("protocol"))):
        if field in report and report[field] != expected:
            raise RuntimeError("报告与课题的版本、快照或协议不一致")
    current = now or utc_now()
    if current.tzinfo is None:
        raise ValueError("生成时间必须包含时区")
    current = current.astimezone(timezone.utc)
    if not report.get("curve"):
        raise ValueError("报告无交易日")
    session = date.fromisoformat(report["curve"][-1]["session"])
    latest = latest_completed_session(Market.US, current)
    if latest is None or session > latest:
        raise ValueError("市场日历不可用或交易日尚未收盘")
    if mode == "shadow" and session != latest:
        raise ValueError(f"研究数据过期，最近收盘为 {latest}，报告截至 {session}")
    if mode == "replay" and session not in market_sessions(
        Market.US, session - timedelta(days=7),
        min(current, datetime.combine(session + timedelta(days=1), datetime.min.time(), timezone.utc))
    ):
        raise ValueError("报告日期不是已收盘交易日")
    action, targets = _targets(state["track"], report, session.isoformat())
    # 研究版本还包含数据指纹。相同策略在新快照上重放，仍归到同一条跟踪序列。
    policy = {k: v for k, v in row["strategy"].items() if k not in {"version", "hypothesis", "summaries"}}
    model = fingerprint([state.get("protocol"), state["track"], state["slot"], state["hard_stop"], policy])
    folder = log.root / "tracking" / mode / state["track"] / model / "US" / session.isoformat()
    with lock(folder / "records.lock"):
        records = sorted(folder.glob("*.json"))
        at = current.isoformat()
        previous = json.loads(records[-1].read_bytes()) if records else None
        if previous:
            if previous["artifact"] == row["artifact"] and previous["version"] == version:
                return previous
            if not correction.strip():
                raise ValueError("已有同日模拟记录，须提供更正原因")
        elif correction.strip():
            raise ValueError("当前日期没有可更正的原记录")
        record = dict(study=name, version=version, model=model, track=state["track"],
                      mode=mode, market="US", session=session.isoformat(),
                      recorded_at=at, first_at=previous["first_at"] if previous else at,
                      snapshot=state["snapshot"], artifact=row["artifact"],
                      revision=len(records)+1, correction=correction.strip(),
                      action=action, targets=targets)
        save(folder / f"{record['revision']:08d}.json", record)
        return record
