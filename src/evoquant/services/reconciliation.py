"""滚动复核已入库日线。跨来源或复权基准变化留给全序列校验。"""
from dataclasses import asdict
from datetime import date, timedelta

from evoquant.domain import Market, new_id, utc_now
from evoquant.providers.base import MarketDataProvider, ProviderBar
from evoquant.providers.failover import _valid
from evoquant.services.kline_completeness import session_closes
from evoquant.services.security_lifecycle import eligible
from evoquant.storage import PostgresConnectionWrapper, PostgreSQLStore, dumps


class FullSeriesRequired(RuntimeError):
    """前复权价格变化无法通过最后几个交易日判断影响起点。"""


def _replace_cn(conn: PostgresConnectionWrapper, symbol: str, day: date,
                bars: list[ProviderBar], stamp: str) -> int:
    received = {str(b.session): b for b in bars if b.market is Market.CN and b.symbol == symbol
                and b.session <= day and b.source == 'baostock' and b.adjusted and _valid(b)}
    old = conn.execute("""SELECT * FROM market_bars WHERE market='CN' AND symbol=?
        ORDER BY session FOR UPDATE""", (symbol,)).fetchall()
    if (not old or len(received) != len(bars) or str(day) not in received
            or any(r['session'] not in received or r['source'] != 'baostock' or not r['adjusted'] for r in old)):
        raise ValueError('整段同源日线未覆盖旧序列')
    revisions = []
    replacements = []
    for row in old:
        session = row['session']
        b = received[session]
        values = (b.open, b.high, b.low, b.close, b.volume, b.amount)
        if values == tuple(row[k] for k in ('open', 'high', 'low', 'close', 'volume', 'amount')):
            continue
        revisions.append((new_id('rev'), 'CN', symbol, session, dumps(dict(row)),
                          dumps({**asdict(b), 'market': 'CN', 'session': session}), stamp))
        replacements.append((session, *values, stamp, symbol))
    if replacements:
        conn.cursor().insert_values('INSERT INTO bar_revisions VALUES ?', revisions)
        conn.cursor().insert_values("""UPDATE market_bars b SET open=r.o, high=r.h, low=r.l,
            close=r.c, volume=r.v, amount=r.a, updated_at=r.t
            FROM (VALUES ?) AS r(d,o,h,l,c,v,a,t,s)
            WHERE b.market='CN' AND b.symbol=r.s AND b.session=r.d""", replacements)
    return len(replacements)


def refresh_cn_series(store: PostgreSQLStore, provider: MarketDataProvider, symbol: str, day: date) -> int:
    with store.connection() as conn:
        start = conn.execute("SELECT MIN(session) FROM market_bars WHERE market='CN' AND symbol=?",
                             (symbol,)).fetchone()[0]
    if not start:
        raise ValueError('找不到原始行情区间')
    bars = provider.sync_bars([symbol], Market.CN, date.fromisoformat(start), day)
    return reconcile(store, symbol, bars, day, Market.CN, full=True)


def reconcile(store: PostgreSQLStore, symbol: str, bars: list[ProviderBar], day: date,
              market: Market = Market.US, *, full: bool = False) -> int:
    """仅更正最后五天的同源终值，已存在的旧值与更正一并提交。"""
    now = utc_now()
    calendar = session_closes(market, day - timedelta(days=20), day)
    if day not in calendar or calendar[day] > now:
        return 0
    if full:
        if market != Market.CN:
            raise ValueError('整段复核仅支持 BaoStock')
        with store.connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtext('evoquant:universe:CN'))")
            if not eligible(conn, market, [symbol], day):
                return 0
            return _replace_cn(conn, symbol, day, bars, now.isoformat())
    sessions = list(calendar)[-5:] if market == Market.US else list(calendar)
    source = 'longbridge' if market is Market.US else 'baostock'
    incoming = {str(b.session): b for b in bars if b.session in sessions
                and b.session <= day and b.symbol == symbol and b.market is market
                and b.source == source and b.adjusted and not b.suspended and _valid(b)
                and (market is Market.CN or b.adjustment)}
    if str(day) not in incoming:
        return 0
    with store.connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(?))", (f'evoquant:universe:{market.value}',))
        if not eligible(conn, market, [symbol], day):
            return 0
        old = conn.execute("""SELECT b.*,a.original_open,a.original_high,a.original_low,a.original_close,
            a.adjustment_factor,a.cash_dividend,a.split_ratio FROM market_bars b
            LEFT JOIN market_bar_adjustments a USING(market,symbol,session,source)
            WHERE b.market=? AND b.symbol=? AND b.session=ANY(?) ORDER BY b.session FOR UPDATE OF b""",
            (market.value, symbol, list(incoming))).fetchall()
        if not old or any(r['source'] != source or not r['adjusted'] for r in old):
            return 0
        if market == Market.CN:
            if any(any(row[k] != getattr(incoming[row['session']], k) for k in ('open', 'high', 'low', 'close'))
                   for row in old):
                raise FullSeriesRequired('BaoStock 价格变化，需核对整段')
            # 更早的交易日只用于发现换基，不做局部覆盖。
            recent = {str(s) for s in sessions[-5:]}
            old = [r for r in old if r['session'] in recent]
            incoming = {s: b for s, b in incoming.items() if s in recent}
        anchors = 0
        changed = 0
        for row in old:
            b = incoming[row['session']]
            if b.adjustment and row['adjustment_factor'] and abs(
                    b.adjustment.factor / row['adjustment_factor'] - 1) > .0001:
                return 0
            if abs(b.close / row['close'] - 1) < .0001:
                anchors += 1
            elif abs(b.close / row['close'] - 1) > .02:
                return 0
        if anchors < min(3, len(old)):
            return 0
        for row in old:
            b = incoming[row['session']]
            key = (market.value, symbol, row['session'], source)
            a = b.adjustment
            fields = ('open', 'high', 'low', 'close', 'volume', 'amount', 'suspended', 'limit_up', 'limit_down')
            values = (b.open, b.high, b.low, b.close, b.volume, b.amount,
                      int(b.suspended), int(b.limit_up), int(b.limit_down))
            raw = (*a.original_ohlc, a.factor, a.cash_dividend, a.split_ratio) if a else ()
            prior = tuple(row[k] for k in ('original_open', 'original_high', 'original_low', 'original_close',
                                          'adjustment_factor', 'cash_dividend', 'split_ratio'))
            if values == tuple(row[k] for k in fields) and (not a or raw == prior):
                continue
            conn.execute("INSERT INTO bar_revisions VALUES (?,?,?,?,?,?,?)",
                         (new_id('rev'), *key[:3], dumps(dict(row)),
                          dumps({**asdict(b), 'market': market.value, 'session': row['session']}), now.isoformat()))
            conn.execute("""UPDATE market_bars SET open=?,high=?,low=?,close=?,volume=?,amount=?,
                suspended=?,limit_up=?,limit_down=?,updated_at=? WHERE market=? AND symbol=? AND session=? AND source=?""",
                (*values, now.isoformat(), *key))
            if a:
                conn.execute("""INSERT INTO market_bar_adjustments
                    (market,symbol,session,source,original_open,original_high,original_low,original_close,
                     adjustment_factor,cash_dividend,split_ratio) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(symbol,market,session,source) DO UPDATE SET
                    original_open=excluded.original_open,original_high=excluded.original_high,
                    original_low=excluded.original_low,original_close=excluded.original_close,
                    adjustment_factor=excluded.adjustment_factor,cash_dividend=excluded.cash_dividend,
                    split_ratio=excluded.split_ratio""", (*key, *raw))
            changed += 1
        # 旧同步被限流时，只在三根早期同源日线验证通过后补最近窗口内的缺口。
        if anchors >= 3:
            known = {row['session'] for row in old}
            for session in sorted(incoming.keys() - known):
                if session <= min(known):
                    continue
                b = incoming[session]
                inserted = conn.execute("""INSERT INTO market_bars (
                    symbol,market,session,open,high,low,close,volume,amount,adjusted,suspended,
                    limit_up,limit_down,source,updated_at) VALUES (?,?,?,?,?,?,?,?,?,1,0,?,?,?,?)
                    ON CONFLICT DO NOTHING""", (symbol, market.value, session, b.open, b.high, b.low,
                    b.close, b.volume, b.amount, int(b.limit_up), int(b.limit_down), source, now.isoformat()))
                if not inserted.rowcount:
                    continue
                if b.adjustment:
                    a = b.adjustment
                    conn.execute("""INSERT INTO market_bar_adjustments
                        (symbol,market,session,source,original_open,original_high,original_low,original_close,
                         adjustment_factor,cash_dividend,split_ratio) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT DO NOTHING""", (symbol, market.value, session, source, *a.original_ohlc,
                                                    a.factor, a.cash_dividend, a.split_ratio))
                changed += 1
        return changed
