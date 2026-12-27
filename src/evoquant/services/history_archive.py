"""NAS 从已复核的动态池逐只补首期十年资料。与每日行情、模拟账户彻底分开。"""
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache
import logging
from threading import Event

from curl_cffi.requests.exceptions import RequestException

from evoquant.domain import Market, utc_now
from evoquant.providers.nasdaq_history import ArchiveRow, fetch_history
from evoquant.services.kline_completeness import session_closes
from evoquant.services.scheduler import pool_maintenance_enabled
from evoquant.storage import PostgreSQLStore, loads

LOGGER = logging.getLogger(__name__)
LOCK = 'evoquant:archive:US'
SOURCE = 'nasdaq:historical'


def decade(day: date) -> date:
    """十个公历年。闰日遇平年退到月末。"""
    try:
        return day.replace(year=day.year - 10)
    except ValueError:
        return day.replace(year=day.year - 10, day=28)


@lru_cache(maxsize=4)
def _calendar(day: date) -> tuple[str, ...]:
    return tuple(map(str, session_closes(Market.US, decade(day), day)))


@dataclass(frozen=True)
class Archive:
    rows: list[ArchiveRow]
    missing: int
    reason: str


def select_window(bars: list[ArchiveRow], start: date, end: date, anchors: dict[str, float]) -> Archive:
    sessions = {s for s in _calendar(end) if s >= start.isoformat()}
    rows = sorted(r for r in bars if r[0] in sessions)
    if not rows or rows[-1][0] != str(end) or str(end) not in anchors:
        raise ValueError('目标日或收盘核验依据缺失')
    prices = {r[0]: float(r[4]) for r in rows}
    if len(prices) != len(rows):
        raise ValueError('日线日期重复')
    # 只核实近期是否属于同一证券。历史拆股、分红口径不由价格相似性推断。
    matches = {s for s, p in anchors.items() if s in prices and abs(prices[s] - p) <= max(.01, p * .002)}
    if str(end) not in matches or len(matches) < min(3, len(anchors), len(sessions)):
        raise ValueError('近期价格与动态池不一致')
    boundary = max((i for i in range(1, len(rows)) if
                    (date.fromisoformat(rows[i][0]) - date.fromisoformat(rows[i - 1][0])).days >= 20), default=0)
    active = rows[boundary:]
    missing = len(sessions) - len(active)
    reason = '长断档前不接续' if boundary else '区间有缺口' if missing else ''
    return Archive(active, missing, reason)


def _pending(store: PostgreSQLStore) -> list[dict]:
    with store.connection() as conn:
        # 只使用最后一份盘前复核，优先补原指数池未覆盖的证券。
        latest = conn.execute("""SELECT id,session FROM us_pool_snapshots
            ORDER BY session DESC,phase DESC LIMIT 1""").fetchone()
        if not latest:
            return []
        latest_id = latest['id']
        cooldown = conn.execute("""SELECT 1 FROM us_archive_state WHERE reason IN
            ('HTTP 429','HTTP 403','HTTP 401') AND retry_after>? LIMIT 1""", (utc_now().isoformat(),)).fetchone()
        if cooldown:
            return []
        rows = conn.execute("""SELECT e.snapshot_id,e.security_id,e.symbol,e.cik,e.listed_on,p.session,
            h.detail,COALESCE(a.attempts,0) AS attempts
            FROM us_pool_entries e JOIN us_pool_snapshots p ON p.id=e.snapshot_id
            JOIN us_history_state h ON h.security_id=e.security_id AND h.session=p.session
                AND h.phase=p.phase AND h.state='ok'
            LEFT JOIN us_archive_state a ON a.security_id=e.security_id
            LEFT JOIN instruments i ON i.symbol=e.symbol AND i.market='US' AND i.tradable=1
            WHERE e.snapshot_id=? AND p.phase='final' AND e.member AND e.reason='' AND e.listed_on IS NOT NULL
              AND e.security_id<>'' AND h.symbol=e.symbol
              AND (a.security_id IS NULL OR (a.state='retry' AND a.retry_after<=?
                   AND a.symbol=e.symbol AND a.cik=e.cik))
              AND NOT EXISTS (SELECT 1 FROM security_events WHERE market='US' AND symbol=e.symbol)
            ORDER BY (a.state='retry') DESC NULLS LAST, (i.symbol IS NULL) DESC,
                     e.listed_on,e.symbol LIMIT 20""", (latest_id, utc_now().isoformat())).fetchall()
        floors = {s: row['effective_on'] for row in conn.execute("""SELECT activated,effective_on
            FROM security_events WHERE market='US' AND kind='spinoff'""").fetchall() for s in loads(row['activated'])}
        return [dict(r, floor=floors.get(r['symbol'], '')) for r in rows]


def _record(store: PostgreSQLStore, item: dict, start: date, archive: Archive | None,
            reason: str, delay: int = 0) -> None:
    now = utc_now()
    rows = archive.rows if archive else []
    attempts = item['attempts'] + 1
    retry = (now + timedelta(seconds=delay)).isoformat() if delay else None
    state = ('partial' if reason else 'ready') if rows else ('retry' if retry and attempts < 4 else 'review')
    key = item['security_id']
    with store.connection() as conn:
        # 网络返回时快照可能已切换，原交易日的任务不得写入新的成分。
        latest = conn.execute("SELECT id FROM us_pool_snapshots ORDER BY session DESC,phase DESC LIMIT 1").fetchone()
        if not latest or latest[0] != item['snapshot_id']:
            return
        result = conn.execute("""INSERT INTO us_archive_state (
            security_id,symbol,cik,target,start_on,first_session,latest_session,bar_count,missing,
            state,attempts,reason,checked_at,retry_after,source)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(security_id) DO UPDATE SET target=excluded.target,start_on=excluded.start_on,
                first_session=excluded.first_session,latest_session=excluded.latest_session,
                bar_count=excluded.bar_count,missing=excluded.missing,state=excluded.state,
                attempts=excluded.attempts,reason=excluded.reason,checked_at=excluded.checked_at,
                retry_after=excluded.retry_after
            WHERE us_archive_state.state='retry' AND us_archive_state.attempts=?
              AND us_archive_state.symbol=excluded.symbol AND us_archive_state.cik=excluded.cik""",
            (key, item['symbol'], item['cik'], item['session'], str(start), rows[0][0] if rows else None,
             rows[-1][0] if rows else None, len(rows), archive.missing if archive else 0, state, attempts,
             reason, now.isoformat(), retry, SOURCE, item['attempts']))
        if result.rowcount and rows:
            conn.cursor().insert_values("INSERT INTO us_archive_bars VALUES ?", [(key, *r) for r in rows])


def _one(store: PostgreSQLStore, item: dict) -> int:
    day = date.fromisoformat(item['session'])
    start = max(decade(day), date.fromisoformat(max(item['floor'], item['listed_on'])))
    prior = loads(item['detail'])
    if prior.get('isolated'):
        start = max(start, date.fromisoformat(prior['first']))
    with store.connection() as conn:
        anchors = dict(conn.execute("""SELECT session,raw_close FROM us_prices WHERE security_id=?
            AND symbol=? AND session>=? AND session<=? ORDER BY session DESC LIMIT 6""",
            (item['security_id'], item['symbol'], str(start), str(day))).fetchall())
    delay = 0
    try:
        archive = select_window(fetch_history(item['symbol'], start, day), start, day, anchors)
    except RequestException as exc:
        status = getattr(exc.response, 'status_code', None)
        reason = f'HTTP {status}' if status else '网络连接异常'
        if status in (401, 403):
            delay = 86400
        elif status == 429:
            delay = 3600
        elif status in (408, 500, 502, 503, 504) or getattr(exc, 'code', None) in (6, 7, 28, 52, 56):
            delay = 60 * 2 ** item['attempts']
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError) as exc:
        reason = str(exc) if type(exc) is ValueError and str(exc) in (
            '未返回对应证券的日线', '日线响应不完整', '日线日期重复',
            '近期价格与动态池不一致', '目标日或收盘核验依据缺失') else '源数据格式异常'
    else:
        _record(store, item, start, archive, archive.reason)
        return 0
    LOGGER.warning('十年回补未通过 market=US provider=nasdaq symbol=%s reason=%s', item['symbol'], reason)
    _record(store, item, start, None, reason, delay)
    return delay


def archive_batch(store: PostgreSQLStore, stop: Event) -> int:
    """仅 NAS 运行。每次小批处理，逐股事务提交，故障重启后按已保存状态接续。"""
    if not pool_maintenance_enabled():
        return 300
    with store.connection() as conn:
        if not conn.execute("SELECT pg_try_advisory_lock(hashtext(?))", (LOCK,)).fetchone()[0]:
            return 60
        try:
            conn.commit()
            items = _pending(store)
            for item in items:
                if stop.wait(1):
                    return 60
                enabled = conn.execute("SELECT enabled FROM schedule_configs WHERE market='US'").fetchone()
                conn.commit()
                if not enabled or not enabled[0]:
                    return 60
                delay = _one(store, item)
                if delay:
                    return delay
            return 2 if items else 60
        finally:
            conn.execute("SELECT pg_advisory_unlock(hashtext(?))", (LOCK,))
