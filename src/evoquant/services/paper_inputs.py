"""研究冻结和模拟使用同一份日线读取逻辑。证券编号由策略显式绑定。"""
from datetime import date, datetime
from math import isfinite

from evoquant.domain import utc_now
from evoquant.services.kline_completeness import session_closes
from evoquant.storage import PostgresConnectionWrapper, PostgreSQLStore
from evoquant.strategies import Strategy

SIGNAL_FIELDS = ('session', 'open', 'high', 'low', 'close', 'volume', 'amount',
                 'suspended', 'limit_up', 'limit_down', 'source')


class Waiting(RuntimeError):
    """行情尚未齐备，保留上一个检查点。"""


def _prices(conn: PostgresConnectionWrapper, spec: Strategy, days: list[str]) -> list:
    pinned = dict(spec.us_security_ids)
    regular = sorted((set(spec.symbols) | {spec.benchmark}) - pinned.keys())
    rows = []
    if regular:
        rows = conn.execute("""
            SELECT b.symbol,b.session,b.open,b.high,b.low,b.close,b.volume,b.amount,
                   b.suspended,b.limit_up,b.limit_down,b.source,b.updated_at,i.lot_size,
                   a.original_open,a.original_high,a.original_low,a.original_close,
                   a.cash_dividend,a.split_ratio
            FROM market_bars b JOIN instruments i USING (market,symbol)
            LEFT JOIN market_bar_adjustments a USING (market,symbol,session,source)
            WHERE b.market=? AND b.symbol=ANY(?) AND b.session=ANY(?)
        """, (spec.market.value, regular, days)).fetchall()
    if pinned:
        # 只按编号取数，同时核对代码和独立历史的成功检查点。不得回退至同名证券。
        rows.extend(conn.execute("""
            SELECT p.symbol,p.session,p.open,p.high,p.low,p.close,p.volume,p.amount,
                   0 AS suspended,0 AS limit_up,0 AS limit_down,p.source,p.updated_at,1 AS lot_size,
                   p.raw_open AS original_open,p.raw_high AS original_high,
                   p.raw_low AS original_low,p.raw_close AS original_close,
                   0 AS cash_dividend,0 AS split_ratio
            FROM unnest(?::text[],?::text[]) wanted(symbol,security_id)
            JOIN us_history_state h USING (symbol,security_id)
            JOIN us_prices p USING (symbol,security_id)
            WHERE p.session=ANY(?) AND p.source='longbridge' AND h.state='ok' AND h.session>=?
        """, (list(pinned), list(pinned.values()), days, days[-1])).fetchall())
    return rows


def _validate_prices(symbol: str, bar: dict) -> None:
    if not all(isfinite(bar[k]) and bar[k] > 0 for k in ('open', 'high', 'low', 'close')):
        raise Waiting(f"{symbol} 在 {bar['session']} 价格无效")
    if not (bar['low'] <= min(bar['open'], bar['close'])
            and max(bar['open'], bar['close']) <= bar['high']):
        raise Waiting(f"{symbol} 在 {bar['session']} 价格区间无效")


def daily_rows(conn: PostgresConnectionWrapper, spec: Strategy, calendar: dict[date, datetime]) -> list[dict]:
    if len(calendar) < spec.lookback:
        raise Waiting('交易日不足以覆盖预热窗口')
    sessions = {str(day): close for day, close in calendar.items()}
    result = {s: dict(session=s, bars={}, signal_bars={}, lots={}) for s in sessions}
    for row in _prices(conn, spec, list(sessions)):
        symbol, session = row['symbol'], row['session']
        record = result[session]
        stamp = datetime.fromisoformat(row['updated_at'])
        if stamp.tzinfo is None or stamp < sessions[session]:
            raise Waiting(f'{symbol} 缺少 {session} 收盘后确认的日线')
        if symbol in record['bars']:
            raise Waiting(f'{symbol} 在 {session} 有多条行情')
        signal = {key: row[key] for key in SIGNAL_FIELDS}
        _validate_prices(symbol, signal)
        bar = dict(signal, split=row['split_ratio'] or 0, dividend=row['cash_dividend'] or 0)
        if row['original_close'] is not None:
            for key in ('open', 'high', 'low', 'close'):
                bar[key] = row['original_' + key]
        _validate_prices(symbol, bar)
        if not all(isfinite(bar[k]) and bar[k] >= 0 for k in ('volume', 'split', 'dividend')):
            raise Waiting(f'{symbol} 在 {session} 的成交数据需要核对')
        record['lots'][symbol] = max(1, row['lot_size'])
        record['signal_bars'][symbol] = signal
        record['bars'][symbol] = bar
    required = set(spec.symbols) | {spec.benchmark}
    for session, record in result.items():
        missing = required - record['bars'].keys()
        if missing:
            raise Waiting(f'{sorted(missing)[0]} 等待 {session} 日线及证券身份核验')
        if spec.us_security_ids:
            record['us_security_ids'] = dict(spec.us_security_ids)
    return list(result.values())


def frozen_rows(store: PostgreSQLStore, spec: Strategy, start: date, end: date) -> list[dict]:
    """按一次只读快照冻结当前修订版本，不能用于推断历史入池资格。"""
    calendar = session_closes(spec.market, start, end)
    if not calendar or max(calendar.values()) > utc_now():
        raise ValueError('请选择有交易且已经收盘的区间')
    with store.connection() as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        return daily_rows(conn, spec, calendar)
