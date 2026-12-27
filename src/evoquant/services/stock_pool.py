"""股票池在数据库中筛选分页，只统计当前页的行情。"""

from evoquant.domain import Market
from evoquant.storage import PostgreSQLStore


class StockPoolService:
    def __init__(self, store: PostgreSQLStore):
        self.store = store

    def page(self, *, page: int, page_size: int, market: Market | None, query: str, manual_only: bool = False,
             username: str = "", favorites_only: bool = False) -> dict:
        filters = ['i.tradable = 1']
        # 登录账号作为连接参数，收藏过滤和标记均在数据库分页前完成。
        source = 'instruments i LEFT JOIN instrument_favorites f ON f.market=i.market AND f.symbol=i.symbol AND f.username=?'
        params: list = [username]
        order = 'i.market COLLATE "C" ASC, i.symbol COLLATE "C" ASC'
        if favorites_only:
            filters.append('f.username IS NOT NULL')
        if market is not None:
            filters.append('i.market = ?')
            params.append(market.value)
        manual_sql = 'EXISTS (SELECT 1 FROM manual_instruments m WHERE m.market=i.market AND m.symbol=i.symbol AND m.active=1)'
        if manual_only:
            filters.append(manual_sql)
        needle = query.strip().lower()
        if needle:
            # LIKE 通配符按普通字符查找，保持原先前端 includes 的语义。
            needle = needle.replace('!', '!!').replace('%', '!%').replace('_', '!_')
            filters.append("LOWER(concat_ws(' ', i.symbol, i.name, i.name_zh, i.sector, i.index_membership)) LIKE ? ESCAPE '!'")
            params.append(f'%{needle}%')
        where = 'WHERE ' + ' AND '.join(filters)
        with self.store.connection() as conn:
            total = int(conn.execute(f'SELECT COUNT(*) AS total FROM {source} {where}',
                                     tuple(params)).fetchone()['total'])
            rows = conn.execute(f'''
                WITH page_items AS MATERIALIZED (
                    SELECT i.*, (f.username IS NOT NULL) AS is_favorite FROM {source} {where}
                    ORDER BY {order} LIMIT ? OFFSET ?
                )
                SELECT i.symbol, i.market, i.name, i.name_zh, i.exchange, i.currency,
                       i.sector, i.index_membership, i.tradable, i.lot_size,
                       {manual_sql} AS is_manual, i.is_favorite,
                       b.bar_count, b.first_session, b.latest_session
                FROM page_items i
                LEFT JOIN LATERAL (
                    SELECT COUNT(*) AS bar_count, MIN(session) AS first_session, MAX(session) AS latest_session
                    FROM market_bars b WHERE b.symbol = i.symbol AND b.market = i.market
                ) b ON TRUE
                ORDER BY {order}
            ''', (*params, page_size, (page - 1) * page_size)).fetchall()
        items = [dict(row) for row in rows]
        for item in items:
            item['tradable'] = bool(item['tradable'])
            item['lot_size'] = int(item['lot_size'])
            item['bar_count'] = int(item['bar_count'])
        return dict(items=items, total=total, page=page, page_size=page_size,
                    pages=(total + page_size - 1) // page_size)
