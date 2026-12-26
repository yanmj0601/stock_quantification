"""每个登录账号独立收藏股票，不影响行情同步范围。"""
from evoquant.domain import Market, utc_now
from evoquant.storage import PostgreSQLStore


class InstrumentFavoriteService:
    def __init__(self, store: PostgreSQLStore):
        self.store = store

    def add(self, username: str, market: Market, symbol: str) -> dict:
        symbol = symbol.strip().upper().replace('.', '-') if market is Market.US else symbol.strip()
        with self.store.connection() as conn:
            exists = conn.execute('''SELECT 1 FROM instruments
                WHERE market=? AND symbol=? AND tradable=1''', (market.value, symbol)).fetchone()
            if not exists:
                raise KeyError(symbol)
            conn.execute('''INSERT INTO instrument_favorites (username, market, symbol, created_at)
                VALUES (?, ?, ?, ?) ON CONFLICT(username, market, symbol) DO NOTHING''',
                (username, market.value, symbol, utc_now().isoformat()))
        return {'market': market.value, 'symbol': symbol, 'is_favorite': True}

    def remove(self, username: str, market: Market, symbol: str) -> None:
        symbol = symbol.strip().upper().replace('.', '-') if market is Market.US else symbol.strip()
        with self.store.connection() as conn:
            conn.execute('DELETE FROM instrument_favorites WHERE username=? AND market=? AND symbol=?',
                         (username, market.value, symbol))
