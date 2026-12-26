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
from evoquant.lab.publication import build, locked_model
from evoquant.providers.yahoo import YahooFinanceProvider
from evoquant.research.inputs import fingerprint, save
from evoquant.research.registry import read_manifest
from evoquant.services.kline_completeness import latest_completed_session, market_sessions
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


def quote_count(day: date, symbols: list[str]) -> int:
    return _query("""SELECT count(*) FROM market_bars WHERE market='US' AND session=%s
                     AND adjusted=1 AND suspended=0 AND volume>0 AND symbol=ANY(%s)
                     AND NOT EXISTS (SELECT 1 FROM bar_sync_jobs WHERE market='US'
                                     AND scheduled_for=%s AND status IN ('queued','running','cancelling'))""",
                  (day.isoformat(), symbols, day.isoformat()))[0][0]


def generate(study: str, version: str, day: date) -> dict:
    log = Journal()
    state = log.raw(study)
    locked_model(state, version)
    manifest = read_manifest(DEFAULT_ROOT)
    anchor = date.fromisoformat(state['training_end'])
    dates = [d.isoformat() for d in market_sessions(Market.US, anchor, utc_now()) if d <= day]
    if not dates or dates[-1] != day.isoformat() or dates[0] != anchor.isoformat():
        raise ValueError('仅可跟踪训练末日及之后已收盘的交易日')
    split = manifest['symbol_split']
    symbols = split['train'] + split['validation']
    anchors = [manifest['coverage'][sym]['last'] for sym in symbols]
    bars = _query("""SELECT b.symbol, b.session, b.open, b.high, b.low, b.close, b.volume, b.source
                     FROM market_bars b JOIN unnest(%s::text[], %s::text[]) a(symbol, last_day)
                     ON b.symbol=a.symbol AND b.session=a.last_day
                     WHERE b.market='US' AND b.adjusted=1 AND b.suspended=0
                     UNION ALL
                     SELECT symbol, session, open, high, low, close, volume, source
                     FROM market_bars WHERE market='US' AND symbol=ANY(%s)
                     AND adjusted=1 AND suspended=0 AND session=ANY(%s)
                     ORDER BY symbol,session""", (symbols, anchors, symbols, dates[1:]))
    etfs = {'SPY': {}, 'QQQ': {}}
    if len(dates) > 1:
        for bar in YahooFinanceProvider().sync_bars(list(etfs), Market.US, anchor, day):
            etfs[bar.symbol][bar.session.isoformat()] = bar.close
    return build(log, DEFAULT_ROOT, study, version, dates, bars, etfs, split['validation'])


def _coverage(data: dict) -> int:
    return sum(bool(item['candles'] and item['candles'][-1][0] == data['as_of_date'])
               for item in data['history'].values())


def _install(result: dict, study: str, version: str, day: date) -> None:
    if (result.get('version') != version or result.get('study_id') != study
            or result.get('as_of_date') != day.isoformat() or result.get('market') != 'US'
            or result.get('mode') != 'locked_simulation' or result.get('robot_default') is not True
            or not _coverage(result)):
        raise ValueError('模拟快照与选用的课题、版本或收盘日不一致')
    path = publication_path()
    with TemporaryDirectory(dir=path.parent) as work:
        tmp = Path(work) / path.name
        save(tmp, result)
        if build_publication_index(tmp) != len(result['history']):
            raise ValueError('快照索引不完整')
        if latest_completed_session(Market.US, utc_now()) != day:
            raise ValueError('交易日已切换，需按最新收盘重新计算')
        tmp.replace(path)
        publication_index_path(tmp).replace(publication_index_path(path))
    LOGGER.info('模拟快照更新 study=%s version=%s session=%s current=%s',
                study, version, day, _coverage(result))


def activate(preview: Path, study: str, version: str, identity: str, day: date) -> None:
    """首次选用或换版须人工指定课题、锁定版本及已核对的预览标识。"""
    with lock(publication_path().with_suffix('.lock'), block=False):
        data = json.loads(preview.read_bytes())
        if identity != data.pop('publication_id', None) or fingerprint(data) != identity:
            raise ValueError('预览已变化，请重新核对')
        data['publication_id'] = identity
        state = Journal().raw(study)
        locked_model(state, version)
        if data['snapshot'] != state['snapshot'] or data['engine'] != state['protocol']:
            raise ValueError('快照或协议不匹配')
        _install(data, study, version, day)


def refresh(day: date) -> bool:
    """同日若行情补齐允许重算；无新收盘或新行情时不重新下载和回放。"""
    path = publication_path()
    if not path.is_file():
        return False
    with lock(path.with_suffix('.lock'), block=False):
        previous = read_publication()
        if (not previous or previous.get('mode') != 'locked_simulation'
                or not previous.get('robot_default') or previous.get('market') != 'US'
                or previous['as_of_date'] > day.isoformat()):
            return False
        current = quote_count(day, list(previous['history']))
        if not current or (previous['as_of_date'] == day.isoformat() and current <= previous.get('quote_count', 0)):
            return False
        study, version = previous['study_id'], previous['version']
        result = generate(study, version, day)
        if (result['version'] != version or result['study_id'] != study
                or result.get('snapshot') != previous.get('snapshot') or result.get('engine') != previous.get('engine')
                or set(result['history']) != set(previous['history'])):
            raise ValueError('日更不能更换训练快照、协议或股票范围')
        if previous['as_of_date'] == day.isoformat() and _coverage(result) <= _coverage(previous):
            return False
        _install(result, study, version, day)
        return True
