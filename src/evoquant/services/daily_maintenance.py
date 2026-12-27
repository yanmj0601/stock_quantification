"""在旧池同步之外独立复核。数据库会话锁覆盖网络调用，业务写入分短事务。"""
from collections import defaultdict
from datetime import date, datetime, time, timedelta
import logging
from zoneinfo import ZoneInfo

import requests

from evoquant.domain import Market, utc_now
from evoquant.providers.baostock import BaostockProvider
from evoquant.providers.longbridge import LongbridgeProvider, _SourceUnavailable
from evoquant.services.kline_completeness import latest_completed_session
from evoquant.services.reconciliation import FullSeriesRequired, reconcile, refresh_cn_series
from evoquant.services.scheduler import SchedulerService, pool_maintenance_enabled
from evoquant.services.us_history import maintain_history
from evoquant.services.us_pool import scan
from evoquant.storage import PostgreSQLStore, dumps, loads

LOGGER = logging.getLogger(__name__)


def refresh_us(store: PostgreSQLStore, day: date, phase: str) -> dict:
    provider = LongbridgeProvider.from_env()
    if not provider:
        raise RuntimeError('缺少长桥配置')
    scan(store, provider, day, phase)
    return maintain_history(store, provider, day, phase)


def refresh_cn(store: PostgreSQLStore, day: date) -> dict:
    provider = BaostockProvider()
    with store.connection() as conn:
        symbols = [r[0] for r in conn.execute(
            "SELECT symbol FROM instruments WHERE market='CN' AND tradable=1 ORDER BY symbol").fetchall()]
        row = conn.execute("""SELECT detail FROM daily_checks WHERE market='CN'
            AND session=? AND phase='final'""", (str(day),)).fetchone()
        prior = loads(row[0]) if row else {}
    expected = len(symbols)
    failures = {}
    corrected = 0
    batch_size = 25
    # 重试时复用本交易日已完成记录。若名单数量变化、回执不完整，重新检查全量。
    retry = prior.get('failures', {})
    if (retry and prior.get('expected') == expected == prior.get('checked', 0) + len(retry)
            and retry.keys() <= set(symbols)):
        symbols = sorted(retry)
        corrected = prior['corrections']
        batch_size = 10
    for start in range(0, len(symbols), batch_size):
        batch = symbols[start:start + batch_size]
        by_symbol = defaultdict(list)
        try:
            for b in provider.sync_bars(batch, Market.CN, day - timedelta(days=14), day):
                by_symbol[b.symbol].append(b)
        except RuntimeError as exc:
            failures.update(dict.fromkeys(batch, type(exc).__name__))
            LOGGER.warning('复核失败 market=CN provider=baostock session=%s offset=%s', day, start)
            continue
        for symbol in batch:
            rows = by_symbol[symbol]
            if not any(b.session == day for b in rows):
                failures[symbol] = '无目标日日线'
                continue
            try:
                corrected += reconcile(store, symbol, rows, day, Market.CN)
            except FullSeriesRequired:
                try:
                    corrected += refresh_cn_series(store, provider, symbol, day)
                except (RuntimeError, ValueError) as exc:
                    failures[symbol] = str(exc)[:100]
                    LOGGER.warning('整段复核失败 market=CN provider=baostock symbol=%s session=%s', symbol, day)
                    continue
    # 必须核实入库结果，单凭源端成功返回不能判定当天已到齐。
    with store.connection() as conn:
        missing = conn.execute("""SELECT i.symbol FROM instruments i WHERE market='CN' AND tradable=1
            AND NOT EXISTS (SELECT 1 FROM market_bars b WHERE b.market=i.market
                            AND b.symbol=i.symbol AND b.session=? AND b.source='baostock')""",
            (str(day),)).fetchall()
    for r in missing:
        failures.setdefault(r[0], '目标日未入库或不同源')
    return dict(expected=expected, checked=max(0, expected - len(failures)),
                corrections=corrected, failures=failures)


def _run(store: PostgreSQLStore, market: Market, day: date, phase: str, now: datetime) -> None:
    key = (market.value, str(day), phase)
    with store.connection() as conn:
        row = conn.execute("SELECT * FROM daily_checks WHERE market=? AND session=? AND phase=?", key).fetchone()
        if row and (row['state'] in ('done', 'blocked') or row['attempts'] >= 4
                    or row['state'] != 'running' and datetime.fromisoformat(row['updated_at']) +
                    timedelta(minutes=10 * 2 ** (row['attempts'] - 1)) > now):
            return
        conn.execute("""INSERT INTO daily_checks VALUES (?,?,?,'running',1,?,'{}')
            ON CONFLICT(market,session,phase) DO UPDATE SET state='running',
            attempts=daily_checks.attempts+1,updated_at=excluded.updated_at""", (*key, now.isoformat()))
    LOGGER.info('开始收盘维护 market=%s session=%s phase=%s', *key)
    try:
        detail = refresh_us(store, day, phase) if market is Market.US else refresh_cn(store, day)
        state = 'partial' if detail['failures'] else 'done'
    except Exception as exc:
        status = getattr(getattr(exc, 'response', None), 'status_code', None)
        transient = (isinstance(exc, (TimeoutError, requests.Timeout, requests.ConnectionError))
                     or status in (408, 429, 500, 502, 503, 504)
                     or isinstance(exc, _SourceUnavailable) and '频率' in str(exc)
                     or type(exc) is ValueError and str(exc).startswith(('交易所目录缺尾行', '报价或市值批次覆盖不足')))
        state = 'retry' if transient else 'blocked'
        detail = {'error': type(exc).__name__, 'http': status}
        if type(exc) in (ValueError, RuntimeError, _SourceUnavailable):
            detail['error'] = str(exc)[:100]
        if isinstance(exc, (OSError, requests.RequestException, RuntimeError, ValueError, _SourceUnavailable)):
            LOGGER.warning('行情维护异常 market=%s session=%s phase=%s reason=%s', *key, detail['error'])
        else:
            LOGGER.exception('行情维护失败 market=%s session=%s phase=%s', *key)
    with store.connection() as conn:
        conn.execute("""UPDATE daily_checks SET state=?,detail=?,updated_at=?
            WHERE market=? AND session=? AND phase=?""", (state, dumps(detail), utc_now().isoformat(), *key))
    LOGGER.info('收盘维护结束 market=%s session=%s phase=%s state=%s', *key, state)


def tick(store: PostgreSQLStore, market: Market, now: datetime | None = None) -> None:
    if not pool_maintenance_enabled():
        return
    now = now or utc_now()
    config = next(c for c in SchedulerService(store).list_configs() if c.market == market)
    if not config.enabled:
        return
    local = now.astimezone(ZoneInfo(config.timezone))
    day = latest_completed_session(market, now)
    if not day or (local.date() == day and local.strftime('%H:%M') < config.run_time):
        return
    if market is Market.CN:
        if local.date() == day and local.hour < 22:
            return
        phase = 'final'
    else:
        verify_at = datetime.combine(day + timedelta(days=1), time(5), local.tzinfo)
        phase = 'final' if local >= verify_at else 'close'
    lock = ('evoquant:maintenance:' + market.value,)
    with store.connection() as conn:
        if not conn.execute("SELECT pg_try_advisory_lock(hashtext(?))", lock).fetchone()[0]:
            return
        try:
            conn.commit()
            _run(store, market, day, phase, now)
        finally:
            conn.execute("SELECT pg_advisory_unlock(hashtext(?))", lock)
