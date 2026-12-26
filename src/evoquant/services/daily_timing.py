"""收盘后跟踪已经明确选用的锁定版本。独立进程只读行情库，不修改课题或审批。"""
from contextlib import closing
from datetime import date
import json
import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import psycopg2

from evoquant.domain import Market, utc_now
from evoquant.lab.control import Journal, lock
from evoquant.lab.data import DEFAULT_ROOT
from evoquant.lab.publication import build, locked_model, requires_vix, verify_preview
from evoquant.providers.cboe_vix import load_increment
from evoquant.providers.yahoo import YahooFinanceProvider
from evoquant.research.inputs import fingerprint, save
from evoquant.research.registry import read_manifest
from evoquant.services.kline_completeness import (
    latest_completed_session, market_sessions, session_close, session_closes,
)
from evoquant.services.timing_publication import (
    build_publication_index, publication_index_path, publication_path, read_publication,
)

LOGGER = logging.getLogger(__name__)


def _query(sql: str, params: tuple) -> list[tuple]:
    # 独立进程不调用会初始化表结构的业务连接池。
    with closing(psycopg2.connect(os.environ['EVOQUANT_DB_URL'], connect_timeout=10,
                                  options='-c statement_timeout=90000')) as db:
        db.set_session(readonly=True)
        with db.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()


def quote_count(day: date, symbols: list[str]) -> int | None:
    """同步中或无法确定收盘时间时返回未知，不能据此撤销已发布的当日信号。"""
    close = session_close(Market.US, day)
    if close is None:
        return None
    return _query("""
        SELECT CASE WHEN EXISTS (SELECT 1 FROM bar_sync_jobs WHERE market='US'
                                 AND status IN ('queued','running','cancelling'))
                    THEN NULL ELSE (
            SELECT count(*) FROM market_bars WHERE market='US' AND session=%s
              AND adjusted=1 AND suspended=0 AND volume>0 AND symbol=ANY(%s)
              AND updated_at::timestamptz >= %s
        ) END""", (day.isoformat(), symbols, close))[0][0]


def _dates(anchor: date, day: date) -> list[str]:
    dates = [d.isoformat() for d in market_sessions(Market.US, anchor, utc_now()) if d <= day]
    if not dates or dates[-1] != day.isoformat() or dates[0] != anchor.isoformat():
        raise ValueError('仅可跟踪训练末日及之后已收盘的交易日')
    return dates


def _quote_window(anchors: dict[str, str], dates: list[str], *, load: bool) -> tuple[str, list[tuple]]:
    """轮询只传每股摘要。回放时同一条查询同时返回摘要与原始行情，避免两次读取不一致。"""
    symbols = list(anchors)
    # 盘中写入的残留行不能在第二天重新混入历史。每股衔接日可能早于训练末日。
    closes = session_closes(Market.US, date.fromisoformat(min(anchors.values())), date.fromisoformat(dates[-1]))
    times = {d.isoformat(): close for d, close in closes.items()}
    anchor_closes = [times.get(d) for d in anchors.values()]
    extra_closes = [times.get(d) for d in dates[1:]]
    rows = _query("""
        WITH quotes AS (
            SELECT b.symbol, b.session, b.open, b.high, b.low, b.close, b.volume, b.source
            FROM market_bars b JOIN unnest(%s::text[], %s::text[], %s::timestamptz[]) a(symbol, last_day, closed)
              ON b.symbol=a.symbol AND b.session=a.last_day
            WHERE b.market='US' AND b.adjusted=1 AND b.suspended=0 AND b.updated_at::timestamptz >= a.closed
            UNION ALL
            SELECT b.symbol, b.session, b.open, b.high, b.low, b.close, b.volume, b.source
            FROM market_bars b JOIN unnest(%s::text[], %s::timestamptz[]) d(stamp, closed)
              ON b.session=d.stamp
            WHERE b.market='US' AND b.symbol=ANY(%s) AND b.adjusted=1 AND b.suspended=0
              AND b.updated_at::timestamptz >= d.closed
        ), revisions AS (
            SELECT symbol, encode(sha256(convert_to(
                       string_agg(row_to_json(q)::text, chr(10) ORDER BY session), 'UTF8')), 'hex') AS revision
            FROM quotes q GROUP BY symbol
        )
        SELECT r.symbol, r.revision, q.session, q.open, q.high, q.low, q.close, q.volume, q.source
        FROM revisions r LEFT JOIN quotes q ON %s AND q.symbol=r.symbol
        ORDER BY r.symbol, q.session
        """, (symbols, list(anchors.values()), anchor_closes, dates[1:], extra_closes, symbols, load))
    revisions = {row[0]: row[1] for row in rows}
    bars = [(row[0], *row[2:]) for row in rows] if load else []
    return fingerprint([dates, anchors, revisions]), bars


def _matches_quotes(data: dict, day: date) -> bool:
    anchors = data.get('quote_anchors')
    if not data.get('quote_fingerprint') or not anchors or set(anchors) != set(data['history']):
        return False
    dates = _dates(date.fromisoformat(data['training_end']), day)
    revision, _ = _quote_window(anchors, dates, load=False)
    return (revision == data['quote_fingerprint']
            and (not data.get('vix_fingerprint')
                 or fingerprint(load_increment(DEFAULT_ROOT, dates)) == data['vix_fingerprint']))


def generate(study: str, version: str, day: date) -> dict:
    log = Journal()
    state = log.raw(study)
    model = locked_model(state, version)
    manifest = read_manifest(DEFAULT_ROOT)
    anchor = date.fromisoformat(state['training_end'])
    dates = _dates(anchor, day)
    vix = load_increment(DEFAULT_ROOT, dates) if requires_vix(model) else None
    split = manifest['symbol_split']
    symbols = split['train'] + split['validation']
    anchors = {sym: manifest['coverage'][sym]['last'] for sym in symbols}
    revision, bars = _quote_window(anchors, dates, load=True)
    etfs = {'SPY': {}, 'QQQ': {}}
    if len(dates) > 1:
        for bar in YahooFinanceProvider().sync_bars(list(etfs), Market.US, anchor, day):
            etfs[bar.symbol][bar.session.isoformat()] = bar.close
    return build(log, DEFAULT_ROOT, study, version, dates, bars, etfs, split['validation'],
                 quote_anchors=anchors, quote_fingerprint=revision, vix=vix)


def _coverage(data: dict) -> int:
    return sum(bool(item['candles'] and item['candles'][-1][0] == data['as_of_date'])
               for item in data['history'].values())


def _withdraw_day(previous: dict) -> dict:
    """已发布当日行情全部撤回，保留此前回放及锁定身份，恢复后仍可续算。"""
    stamp = previous['as_of_date']
    result = {k: v for k, v in previous.items() if k not in ('history', 'publication_id', 'quote_fingerprint')}
    result.update(signals_unavailable=True, quote_count=0, history={})
    for symbol, item in previous['history'].items():
        candles = item['candles']
        if candles and candles[-1][0] == stamp:
            item = dict(item, candles=candles[:-1], points=[p for p in item['points'] if p['session'] != stamp])
            if item.get('spans'):
                item['spans'] = [[a, candles[-2][0] if b == stamp else b]
                                 for a, b in item['spans'] if a != stamp]
        result['history'][symbol] = item
    result['publication_id'] = fingerprint(result)
    return result


def _install(result: dict, study: str, version: str, day: date, *, expected_id: str | None = None) -> bool:
    withdrawn = bool(result.get('signals_unavailable'))
    if (result.get('version') != version or result.get('study_id') != study
            or result.get('as_of_date') != day.isoformat() or result.get('market') != 'US'
            or result.get('mode') != 'locked_simulation' or result.get('robot_default') is not True
            or (withdrawn and expected_id is None) or (_coverage(result) == 0) != withdrawn):
        raise ValueError('模拟快照与选用的课题、版本或收盘日不一致')
    path = publication_path()
    with TemporaryDirectory(dir=path.parent) as work:
        tmp = Path(work) / path.name
        save(tmp, result)
        if build_publication_index(tmp) != len(result['history']):
            raise ValueError('快照索引不完整')
        # 人工核对预览期间行情也可能被修订。训练末日直接用冻结行情，无须增量覆盖。
        count = quote_count(day, list(result['history']))
        incremental = result.get('training_end') != day.isoformat()
        check_inputs = expected_id is None or result.get('quote_fingerprint')
        if (count is None or (incremental and (count == 0) != withdrawn)
                or (check_inputs and not _matches_quotes(result, day))):
            if expected_id is None:
                source = '个股或 VIX' if result.get('vix_fingerprint') else '个股'
                raise ValueError(f'行情同步中或{source}行情已变化，请重新预览')
            LOGGER.warning('行情同步中或输入已变化，放弃本次日更 study=%s version=%s session=%s',
                           study, version, day)
            return False
        if latest_completed_session(Market.US, utc_now()) != day:
            raise ValueError('交易日已切换，需按最新收盘重新计算')
        if expected_id is not None and (read_publication() or {}).get('publication_id') != expected_id:
            LOGGER.warning('原快照已切换，放弃本次日更 study=%s version=%s session=%s', study, version, day)
            return False
        tmp.replace(path)
        publication_index_path(tmp).replace(publication_index_path(path))
    LOGGER.info('模拟快照更新 study=%s version=%s session=%s current=%s',
                study, version, day, _coverage(result))
    return True


def activate(preview: Path, study: str, version: str, identity: str, day: date) -> None:
    """首次选用或换版须人工指定课题、锁定版本及已核对的预览标识。"""
    with lock(publication_path().with_suffix('.lock'), block=False):
        data = json.loads(preview.read_bytes())
        if identity != data.pop('publication_id', None) or fingerprint(data) != identity:
            raise ValueError('预览已变化，请重新核对')
        data['publication_id'] = identity
        verify_preview(Journal(), DEFAULT_ROOT, study, version, data)
        _install(data, study, version, day)


def refresh(day: date) -> bool:
    """旧快照首次续算补入指纹，之后仅在收盘日或增量行情内容变化时下载和回放。"""
    path = publication_path()
    if not path.is_file():
        return False
    with lock(path.with_suffix('.lock'), block=False):
        previous = read_publication()
        if (not previous or not previous.get('publication_id') or previous.get('mode') != 'locked_simulation'
                or not previous.get('robot_default') or previous.get('market') != 'US'
                or previous['as_of_date'] > day.isoformat()):
            return False
        count = quote_count(day, list(previous['history']))
        if count is None:
            return False
        study, version = previous['study_id'], previous['version']
        same_day = previous['as_of_date'] == day.isoformat()
        if count == 0:
            if (not same_day or previous.get('training_end') == day.isoformat()
                    or previous.get('signals_unavailable') or not previous['history']):
                return False
            result = _withdraw_day(previous)
        else:
            if same_day and _matches_quotes(previous, day):
                return False
            result = generate(study, version, day)
        if (result['version'] != version or result['study_id'] != study
                or result.get('snapshot') != previous.get('snapshot') or result.get('engine') != previous.get('engine')
                or result.get('artifact') != previous.get('artifact')
                or bool(result.get('vix_fingerprint')) != bool(previous.get('vix_fingerprint'))
                or set(result['history']) != set(previous['history'])):
            raise ValueError('日更不能更换训练快照、协议、归档或股票范围')
        return _install(result, study, version, day, expected_id=previous['publication_id'])
