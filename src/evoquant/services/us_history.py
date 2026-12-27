"""动态池独立历史。按证券编号写入，补缺不穿越分拆和身份边界。"""
from datetime import date, timedelta
from decimal import Decimal
from functools import lru_cache
import logging
from statistics import median

from evoquant.domain import Market, new_id, utc_now
from evoquant.providers.base import ProviderBar
from evoquant.providers.failover import _valid
from evoquant.providers.longbridge import LongbridgeProvider, _SourceUnavailable
from evoquant.providers.us_directory import Candidate
from evoquant.services.kline_completeness import session_closes
from evoquant.services.reconciliation import reconcile
from evoquant.storage import PostgreSQLStore, dumps, loads

LOGGER = logging.getLogger(__name__)


class NeedFullHistory(RuntimeError):
    """复权基准变化或间隔过长，需整窗重取。"""


@lru_cache(maxsize=4)
def _sessions(day: date) -> dict:
    return session_closes(Market.US, day - timedelta(days=365 * 10), day)


def save_prices(store: PostgreSQLStore, item: Candidate, day: date, bars: list[ProviderBar],
                *, full: bool) -> dict:
    sessions = _sessions(day)
    now = utc_now()
    if not item.listed_on or not item.security_id or day not in sessions or sessions[day] > now:
        raise ValueError('缺起始日期、证券身份或尚未收盘')
    floor = date.fromisoformat(item.listed_on)
    key = item.security_id
    symbol = item.symbol
    received = {}
    for bar in bars:
        if bar.session < floor or bar.session > day or bar.session not in sessions:
            continue
        if (bar.session in received or bar.symbol != symbol or bar.market != Market.US
                or bar.source != 'longbridge' or not bar.adjustment or not _valid(bar)):
            raise ValueError('日线重复、代码或来源错误')
        received[bar.session.isoformat()] = (*bar.adjustment.original_ohlc, bar.open, bar.high, bar.low,
                                             bar.close, bar.volume, bar.amount)
    if str(day) not in received:
        raise ValueError('无目标日日线')
    ordered = sorted(received)
    # 长期停牌与代码复用不能只靠代码区分。断档之前的值不参与研究，原始回执留档。
    boundary = max((b for a, b in zip(ordered, ordered[1:])
                    if (date.fromisoformat(b) - date.fromisoformat(a)).days >= 20), default='')
    isolated = {s: received.pop(s) for s in ordered if s < boundary}
    with store.connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(?))", ('us_price:' + key,))
        if isolated:
            archived = 'unverified:' + key
            conn.cursor().insert_values("""INSERT INTO us_prices VALUES ?
                ON CONFLICT DO NOTHING""", [(archived, session, symbol, *values, 'longbridge', now.isoformat())
                                         for session, values in isolated.items()])
        existing = conn.execute("""SELECT min(session),max(session),count(*) FROM us_prices WHERE security_id=?""",
                                (key,)).fetchone()
        old = {r['session']: r for r in conn.execute(
            "SELECT * FROM us_prices WHERE security_id=? AND session>=? ORDER BY session",
            (key, existing[0] if full else min(received))).fetchall()} if existing[2] else {}
        if existing[0] and boundary and existing[0] < boundary:
            raise ValueError('已有序列跨越长断档，需先核实证券身份')
        if existing[1] and existing[1] > str(day):
            raise ValueError('已有更新日线')
        overlap = old.keys() & received.keys()
        rebase = any(abs((received[s][7] / received[s][3]) /
                         (old[s]['close'] / old[s]['raw_close']) - 1) > 1e-6 for s in overlap)
        if existing[2] and not full and (not overlap or rebase):
            raise NeedFullHistory('需要重新核对完整序列')
        if existing[2] and not overlap:
            raise ValueError('历史断档超过可回取范围，保留原序列')
        if rebase and len(overlap) != existing[2]:
            # 库中可能已积累超过接口上限的历史。仅用最早一段同源重叠区验证旧基准。
            anchors = sorted(overlap)[:30]
            ratios = [received[s][7] / old[s]['close'] for s in anchors
                      if received[s][3] == old[s]['raw_close']]
            if len(ratios) < 5 or max(abs(r / median(ratios) - 1) for r in ratios) > .001:
                raise ValueError('重叠窗口复权比例不稳定，保留原序列')
            ratio = median(ratios)
            for session in old.keys() - received.keys():
                if session >= min(overlap):
                    raise ValueError('换基窗口内部缺失，保留原序列')
                row = old[session]
                received[session] = (*row[3:7], *(p * ratio for p in row[7:11]), *row[11:13])
        revised, rows = [], []
        for session, values in received.items():
            previous = old.get(session)
            if previous:
                if previous['symbol'] != symbol:
                    raise ValueError('同证券历史代码不一致')
                if tuple(previous[3:13]) == values:
                    continue
                revised.append((new_id('rev'), 'US', symbol, session, dumps(dict(previous)),
                                dumps({'security_id': key, 'ohlcv': values}), now.isoformat()))
            rows.append((key, session, symbol, *values, 'longbridge', now.isoformat()))
        if revised:
            conn.cursor().insert_values('INSERT INTO bar_revisions VALUES ?', revised)
        if rows:
            conn.cursor().insert_values("""INSERT INTO us_prices VALUES ? ON CONFLICT(security_id,session)
                DO UPDATE SET raw_open=excluded.raw_open,raw_high=excluded.raw_high,raw_low=excluded.raw_low,
                raw_close=excluded.raw_close,open=excluded.open,high=excluded.high,low=excluded.low,
                close=excluded.close,volume=excluded.volume,amount=excluded.amount,updated_at=excluded.updated_at""", rows)
        first = min(existing[0] or min(received), min(received))
        count = existing[2] + len(rows) - len(revised)
        start = date.fromisoformat(first)
        expected = sum(s >= start for s in sessions)
        archived_rows = conn.execute("SELECT count(*) FROM us_prices WHERE security_id=?",
                                     ('unverified:' + key,)).fetchone()[0]
        return dict(isolated=archived_rows, inserted=len(rows) - len(revised), revisions=len(revised), count=count,
                    first=first, gaps=max(expected - count, 0), latest=str(day))


def _state(store: PostgreSQLStore, item: Candidate, day: date, phase: str, state: str, detail: dict) -> None:
    with store.connection() as conn:
        conn.execute("""INSERT INTO us_history_state VALUES (?,?,?,?,?,1,?,?)
            ON CONFLICT(security_id) DO UPDATE SET symbol=excluded.symbol,
            session=excluded.session,phase=excluded.phase,state=excluded.state,detail=excluded.detail,
            checked_at=excluded.checked_at, attempts=CASE WHEN (us_history_state.session, us_history_state.phase)
                =(excluded.session,excluded.phase) THEN us_history_state.attempts+1 ELSE 1 END""",
            (item.security_id, item.symbol, str(day), phase, state, dumps(detail), utc_now().isoformat()))


def maintain_history(store: PostgreSQLStore, provider: LongbridgeProvider, day: date, phase: str) -> dict:
    with store.connection() as conn:
        rows = conn.execute("""SELECT e.*,h.session AS checked,h.phase AS last_phase,h.state,h.detail
            FROM us_pool_snapshots p JOIN us_pool_entries e ON p.id=e.snapshot_id
            LEFT JOIN us_history_state h USING(security_id)
            WHERE p.session=? AND p.phase=? AND e.member AND e.reason='' ORDER BY e.symbol""",
            (str(day), phase)).fetchall()
        floors = {s: r['effective_on'] for r in conn.execute("""SELECT activated,effective_on
            FROM security_events WHERE market='US' AND kind='spinoff'""").fetchall() for s in loads(r['activated'])}
        legacy = {r[0] for r in conn.execute("""SELECT i.symbol FROM instruments i CROSS JOIN LATERAL
            (SELECT source FROM market_bars WHERE market='US' AND symbol=i.symbol ORDER BY session DESC LIMIT 1) b
            WHERE i.tradable=1 AND i.market='US' AND b.source='longbridge'""").fetchall()}
    failures = {}
    corrections = 0
    processed = set()
    for r in rows:
        if (r['checked'], r['last_phase'], r['state']) == (str(day), phase, 'ok'):
            processed.add(r['symbol'])
            continue
        symbol = r['symbol']
        item = Candidate(symbol, r['name'], r['cik'], r['security_id'], max(r['listed_on'], floors.get(symbol, '')))
        full = (not r['checked'] or (r['change'] == 'join' and r['checked'] != str(day))
                or r['state'] != 'ok'
                or (day - date.fromisoformat(r['checked'])).days > 4
                or (loads(r['detail']).get('gaps', 0) > 0 and day.weekday() == 4))
        try:
            bars = provider.recent(symbol, 1000 if full else 6)
            target = next((b for b in bars if b.session == day), None)
            if not target or not target.adjustment or Decimal(str(target.adjustment.original_ohlc[-1])) != r['price']:
                raise ValueError('目标日日线未到或原始收盘价与快照冲突')
            try:
                detail = save_prices(store, item, day, bars, full=full)
            except NeedFullHistory:
                bars = provider.recent(symbol, 1000)
                detail = save_prices(store, item, day, bars, full=True)
            if symbol in legacy:
                corrections += reconcile(store, symbol, bars, day)
            _state(store, item, day, phase, 'ok', detail)
            processed.add(symbol)
        except _SourceUnavailable:
            raise
        except Exception as exc:
            reason = str(exc)[:100] if type(exc) is ValueError else type(exc).__name__
            LOGGER.warning('日线回补失败 market=US provider=longbridge symbol=%s session=%s error=%s',
                           symbol, day, reason)
            failures[symbol] = reason
            _state(store, item, day, phase, 'failed', {'error': reason})
    # 未达动态池门槛的旧成分仍需复核原行情。
    if phase == 'final':
        for symbol in sorted(legacy - processed - failures.keys()):
            try:
                corrections += reconcile(store, symbol, provider.recent(symbol, 6), day)
            except _SourceUnavailable:
                raise
            except Exception as exc:
                failures[symbol] = type(exc).__name__
    return dict(expected=len(rows), checked=len(processed), corrections=corrections, failures=failures)
