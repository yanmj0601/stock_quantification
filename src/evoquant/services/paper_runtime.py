"""现有后台的日线模拟调度。短事务领取，计算结束后复核令牌再提交整天账本。"""
from dataclasses import asdict
from datetime import date, datetime, time, timedelta
import hashlib
import logging
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
from zoneinfo import ZoneInfo

from evoquant.domain import Market, new_id, utc_now
from evoquant.services.kline_completeness import latest_completed_session, session_closes
from evoquant.services.paper_alerts import observe
from evoquant.services.paper_execution import advance_day, check_jump, execution_version, fingerprint
from evoquant.storage import PostgreSQLStore, dumps, loads
from evoquant.strategies import CATALOG, Strategy

LOGGER = logging.getLogger(__name__)
PACKAGE = Path(__file__).resolve().parents[1] / 'strategies'


class Waiting(RuntimeError):
    """行情尚未齐备，保留上一个检查点。"""


def definition(spec: Strategy) -> dict:
    code = (PACKAGE / f'{spec.module}.py').read_bytes()
    return {**asdict(spec), 'revision': hashlib.sha256(code).hexdigest()}


def run_strategy(spec: Strategy, context: dict) -> list:
    with subprocess.Popen(
        [sys.executable, '-I', '-B', str(PACKAGE / 'worker.py'), spec.module],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        cwd=PACKAGE, start_new_session=True, env={'OPENBLAS_NUM_THREADS': '1', 'OMP_NUM_THREADS': '1'},
    ) as child:
        try:
            result, _ = child.communicate(dumps(context).encode(), timeout=30)
        except subprocess.TimeoutExpired:
            os.killpg(child.pid, signal.SIGKILL)
            child.wait()
            raise RuntimeError('策略计算超时') from None
        if child.returncode:
            raise RuntimeError('策略子进程执行失败')
    return loads(result.decode())


def _opening(market: Market, session: date) -> datetime:
    zone = ZoneInfo('America/New_York' if market == Market.US else 'Asia/Shanghai')
    return datetime.combine(session, time(9, 30), zone)


def _read_inputs(conn, spec: Strategy, session: date, previous: dict | None) -> tuple:
    symbols = sorted(set(spec.symbols) | {spec.benchmark})
    if conn.execute("""SELECT 1 FROM bar_sync_jobs WHERE market=?
                       AND status IN ('queued','running','cancelling') LIMIT 1""",
                    (spec.market.value,)).fetchone():
        raise Waiting('等待本市场的日线同步结束')
    if not conn.execute('SELECT pg_try_advisory_xact_lock(hashtext(?))',
                        ('evoquant:maintenance:' + spec.market.value,)).fetchone()[0]:
        raise Waiting('等待收盘复核结束')
    since = session - timedelta(days=max(20, spec.lookback * 2 + 15))
    calendar = session_closes(spec.market, since, session)
    days = list(calendar)[-spec.lookback:]
    if len(days) < spec.lookback:
        raise Waiting('历史交易日不足')
    rows = conn.execute("""
        SELECT b.symbol,b.session,b.open,b.high,b.low,b.close,b.volume,b.amount,
               b.suspended,b.limit_up,b.limit_down,b.source,b.updated_at,i.lot_size,
               a.original_open,a.original_high,a.original_low,a.original_close,
               a.cash_dividend,a.split_ratio
        FROM market_bars b JOIN instruments i USING (market,symbol)
        LEFT JOIN market_bar_adjustments a USING (market,symbol,session,source)
        WHERE b.market=? AND b.symbol=ANY(?) AND b.session=ANY(?) ORDER BY b.session
    """, (spec.market.value, symbols, [d.isoformat() for d in days])).fetchall()
    history = {symbol: [] for symbol in symbols}
    bars, lots = {}, {}
    for row in rows:
        symbol = row['symbol']
        day = date.fromisoformat(row['session'])
        stamp = datetime.fromisoformat(row['updated_at'])
        if stamp.tzinfo is None or stamp < calendar[day]:
            raise Waiting(f'{symbol} 缺少 {day} 收盘后确认的日线')
        item = {key: row[key] for key in ('session', 'open', 'high', 'low', 'close', 'volume',
                                           'amount', 'suspended', 'limit_up', 'limit_down', 'source')}
        if not all(math.isfinite(item[k]) and item[k] > 0 for k in ('open', 'high', 'low', 'close')):
            raise Waiting(f'{symbol} 在 {day} 价格无效')
        history[symbol].append(item)
        if day != session:
            continue
        # 信号使用仓库序列，成交和持仓优先用同源原价，不重复复权。
        bar = dict(item, split=row['split_ratio'] or 0, dividend=row['cash_dividend'] or 0)
        if row['original_close'] is not None:
            for key in ('open', 'high', 'low', 'close'):
                bar[key] = row['original_' + key]
        if (not all(math.isfinite(bar[k]) and bar[k] > 0 for k in ('open', 'high', 'low', 'close'))
                or not all(math.isfinite(bar[k]) and bar[k] >= 0 for k in ('volume', 'split', 'dividend'))):
            raise Waiting(f'{symbol} 的成交数据需要核对')
        lots[symbol] = max(1, row['lot_size'])
        bars[symbol] = bar
    for symbol in symbols:
        if len(history[symbol]) < spec.lookback:
            raise Waiting(f'{symbol} 等待 {session} 及所需历史日线补齐')
    try:
        check_jump(previous, bars)
    except ValueError as exc:
        raise Waiting(str(exc)) from exc
    return history, bars, lots


class PaperRuntime:
    def __init__(self, store: PostgreSQLStore):
        self.store = store

    def switch(self, key: str, enabled: bool, user: str, now: datetime | None = None) -> None:
        spec = CATALOG.get(key)
        now = now or utc_now()
        stamp = now.isoformat()
        with self.store.connection() as conn:
            if spec:
                conn.execute("""
                    INSERT INTO paper_accounts(id,strategy_key,definition,changed_by,changed_at)
                    VALUES (?,?,?,?,?) ON CONFLICT(strategy_key) DO NOTHING
                """, (new_id('paper'), key, dumps(definition(spec)), user, stamp))
            row = conn.execute('SELECT * FROM paper_accounts WHERE strategy_key=? FOR UPDATE',
                               (key,)).fetchone()
            if not row:
                raise KeyError('策略不存在')
            if enabled and (not spec or row['definition'] != dumps(definition(spec))):
                raise RuntimeError('策略版本已变更，需以新编号发布')
            if row['enabled'] == enabled and row['status'] != 'error':
                return
            if enabled and row['enabled']:
                conn.execute("""UPDATE paper_accounts SET status='ready',message='',checked_at=NULL
                                WHERE id=?""", (row['id'],))
                return
            start = latest_completed_session(spec.market, now) if enabled else None
            if enabled and not start:
                raise RuntimeError('无法确认最近收盘日')
            conn.execute("""
                UPDATE paper_accounts SET enabled=?,status=?,message='',attempt=NULL,lease_until=NULL,
                    trade_from=?,activated_at=?,changed_by=?,changed_at=?,checked_at=NULL WHERE id=?
            """, (enabled, 'ready' if enabled else 'paused', start.isoformat() if start else None,
                  stamp if enabled else row['activated_at'], user, stamp, row['id']))
            if not enabled:
                observe(conn, row['id'], 'paused', '')
        LOGGER.info('模拟策略启停 strategy=%s enabled=%s user=%s', key, enabled, user)

    def tick(self, now: datetime | None = None) -> None:
        with self.store.connection() as conn:
            keys = [r[0] for r in conn.execute(
                'SELECT strategy_key FROM paper_accounts WHERE enabled ORDER BY checked_at NULLS FIRST'
            ).fetchall()]
        for key in keys:
            try:
                self._advance(key, now or utc_now())
            except Exception:
                LOGGER.exception('模拟账户调度失败 strategy=%s', key)

    def _advance(self, key: str, now: datetime) -> None:
        attempt, stamp = new_id('attempt'), now.isoformat()
        with self.store.connection() as conn:
            row = conn.execute("""
                SELECT * FROM paper_accounts WHERE strategy_key=? AND enabled
                AND (lease_until IS NULL OR lease_until < ?) FOR UPDATE SKIP LOCKED
            """, (key, stamp)).fetchone()
            if not row:
                return
            spec = CATALOG.get(key)
            if not spec or dumps(definition(spec)) != row['definition']:
                conn.execute("""UPDATE paper_accounts SET enabled=FALSE,status='paused',
                                message='策略版本已变更，保留历史账本',attempt=NULL,lease_until=NULL
                                WHERE id=?""", (row['id'],))
                observe(conn, row['id'], 'paused', '')
                return
            if row['status'] == 'error' and row['checked_at'] > (now - timedelta(minutes=5)).isoformat():
                return
            conn.execute("""UPDATE paper_accounts SET attempt=?,lease_until=?,status='running',checked_at=?
                            WHERE id=?""", (attempt, (now + timedelta(minutes=2)).isoformat(), stamp, row['id']))
        try:
            target = latest_completed_session(spec.market, now)
            last = date.fromisoformat(row['last_session']) if row['last_session'] else None
            if not target:
                raise Waiting('交易日历暂不可用')
            if last and last >= target:
                self._finish(row['id'], attempt, 'current', '已更新至最近收盘日')
                return
            session = date.fromisoformat(row['trade_from'])
            if last:
                session = next(iter(session_closes(spec.market, last + timedelta(days=1), target)))
            if session > target:
                raise Waiting('等待交易日收盘')
            with self.store.connection() as conn:
                previous = None
                if last:
                    previous = loads(conn.execute(
                        'SELECT snapshot FROM paper_days WHERE account_id=? AND session=?',
                        (row['id'], row['last_session'])).fetchone()[0])
                history, bars, lots = _read_inputs(conn, spec, session, previous)
            allowed = datetime.fromisoformat(row['activated_at']) < _opening(spec.market, session)
            decide = session.isoformat() >= row['trade_from']
            day = advance_day(spec, session.isoformat(), previous, history, bars, lots, allowed,
                              decide, run_strategy)
            # 保留当时看到的序列与启停边界，后续修订行情不能改变历史模拟的核验依据。
            evidence = dict(history=history, lots=lots, allow_fills=allowed, decide=decide,
                            execution=execution_version(), first=previous is None)
            digest = fingerprint(day['session'], bars, evidence)
            self._finish(row['id'], attempt, 'current' if session == target else 'ready',
                         '已更新至最近收盘日' if session == target else '正在逐日补算', day, digest, evidence)
        except Waiting as exc:
            self._finish(row['id'], attempt, 'waiting', str(exc))
        except Exception as exc:
            LOGGER.exception('模拟计算失败 strategy=%s attempt=%s', key, attempt)
            self._finish(row['id'], attempt, 'error', f'计算失败（{type(exc).__name__}），5 分钟后重试')

    def _finish(self, account: str, attempt: str, status: str, message: str,
                day: dict | None = None, digest: str = '', evidence: dict | None = None) -> None:
        with self.store.connection() as conn:
            # 暂停和租约接管会替换令牌。迟到的结果不能推进检查点。
            changed = conn.execute("""
                UPDATE paper_accounts SET status=?,message=?,attempt=NULL,lease_until=NULL,
                    last_session=COALESCE(?,last_session)
                WHERE id=? AND enabled AND attempt=?
            """, (status, message, day['session'] if day else None, account, attempt))
            if changed.rowcount and day:
                conn.execute("""
                    INSERT INTO paper_days(account_id,session,equity,daily_return,benchmark,
                                           snapshot,input_hash,recorded_at) VALUES (?,?,?,?,?,?,?,?)
                """, (account, day['session'], day['equity'], day['daily_return'], day['benchmark'],
                      dumps(day), digest, utc_now().isoformat()))
                if not evidence:
                    raise ValueError('缺少模拟运行输入')
                conn.execute("""INSERT INTO paper_day_inputs(account_id,session,payload)
                                VALUES (?,?,?)""", (account, day['session'], dumps(evidence)))

            if changed.rowcount and (day or status in ('error', 'waiting')):
                observe(conn, account, status, message, day)
