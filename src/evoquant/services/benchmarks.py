"""基准行情独立存储，不进入股票池。"""
from datetime import date, timedelta
from evoquant.domain import Market, utc_now
from evoquant.services.market_data import _bar_from_row

US_INDICES = ('^GSPC', '^IXIC')
MARKET_BENCHMARKS = {Market.US: ('SPY', 'QQQ', *US_INDICES), Market.CN: ('000300.SH',)}
COLUMNS = 'symbol,market,session,open,high,low,close,volume,amount,adjusted,suspended,limit_up,limit_down,source,updated_at'


class BenchmarkDataService:
    def __init__(self, store):
        self.store = store

    def bars(self, market, symbol):
        with self.store.connection() as conn:
            rows = conn.execute('SELECT * FROM benchmark_bars WHERE market=? AND symbol=? ORDER BY session',
                                (market.value, symbol)).fetchall()
        return [_bar_from_row(row) for row in rows]

    def sync(self, provider, market=Market.US, symbol='SPY', today=None, *, before_write=None, required_session=None):
        today = today or date.today()
        previous = self.bars(market, symbol)
        start = min(today-timedelta(days=365*5), previous[0].session) if previous else today-timedelta(days=365*5)
        rows = [bar for bar in provider.sync_bars([symbol], market, start, today + timedelta(days=1))
                if bar.session <= today]
        if not rows or len({row.source for row in rows}) != 1:
            return False
        if required_session and not any(row.session == required_session for row in rows):
            return False
        if previous and not {row.session for row in previous}.issubset({row.session for row in rows}):
            return False
        now = utc_now().isoformat()
        columns = COLUMNS.split(',')
        update = ','.join(f'{column}=excluded.{column}' for column in columns[3:])
        values = [(row.symbol,row.market.value,row.session.isoformat(),row.open,row.high,row.low,row.close,
                   row.volume,row.amount,int(row.adjusted),int(row.suspended),int(row.limit_up),int(row.limit_down),row.source,now)
                  for row in rows]
        with self.store.connection() as conn:
            if before_write is not None:
                before_write(conn)
            conn.executemany(f'INSERT INTO benchmark_bars({COLUMNS}) VALUES ({",".join("?" for _ in columns)}) '
                             f'ON CONFLICT(symbol,market,session) DO UPDATE SET {update}',values)
        return True
