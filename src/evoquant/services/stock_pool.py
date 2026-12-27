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

    def dynamic_page(self, *, page: int, page_size: int, market: Market | None, query: str, view: str) -> dict:
        """独立浏览最新快照，不根据代码推断旧主档的自选、权限或行情。"""
        with self.store.connection() as conn:
            latest = conn.execute("""SELECT id,session,phase,effective_on FROM us_pool_snapshots
                ORDER BY session DESC,phase DESC LIMIT 1""").fetchone()
            if not latest or market not in (None, Market.US):
                return dict(items=[], total=0, page=page, page_size=page_size, pages=0)
            filters = {'members': 'e.member', 'pending': "e.reason<>''", 'exits': "e.change='exit'"}
            where = """WHERE e.snapshot_id=? AND strpos(lower(concat_ws(' ',e.symbol,e.name,e.reason)),?)>0
                       AND """ + filters[view]
            params = (latest['id'], query.strip().lower())
            total = conn.execute("SELECT COUNT(*) FROM us_pool_entries e " + where, params).fetchone()[0]
            rows = conn.execute(f"""WITH page_items AS MATERIALIZED (
                SELECT e.* FROM us_pool_entries e {where} ORDER BY e.symbol LIMIT ? OFFSET ?
            ) SELECT e.symbol,e.name,'US' AS market,'' AS name_zh,e.reason,e.change,e.member,
                '美股动态池' AS index_membership,false AS is_manual,false AS is_favorite,
                b.bar_count,b.first_session,b.latest_session,
                a.first_session AS archive_first,a.latest_session AS archive_last,
                a.bar_count AS archive_count,a.state AS archive_state,a.reason AS archive_reason,
                a.missing AS archive_missing,
                CASE WHEN e.reason<>'' THEN '待核' WHEN e.change='exit' THEN '移出'
                     WHEN h.state='failed' AND h.session=? THEN '回补异常'
                     WHEN b.latest_session IS DISTINCT FROM ? THEN '待补齐'
                     WHEN (h.detail::jsonb->>'isolated')::int>0 THEN '早期数据已隔离'
                     WHEN h.detail::jsonb->>'gaps' NOT IN ('0','') THEN '历史有缺口'
                     ELSE '已到齐' END AS history_status
                FROM page_items e LEFT JOIN us_history_state h USING(security_id)
                LEFT JOIN us_archive_state a ON a.security_id=e.security_id AND a.symbol=e.symbol AND a.cik=e.cik
                LEFT JOIN LATERAL (SELECT count(*) AS bar_count,min(session) AS first_session,
                    max(session) AS latest_session FROM us_prices b WHERE b.security_id=e.security_id) b ON TRUE
                ORDER BY e.symbol""",
                (*params, page_size, (page - 1) * page_size, latest['session'], latest['session'])).fetchall()
        return dict(items=[dict(r) for r in rows], total=total, page=page, page_size=page_size,
                    pages=(total + page_size - 1) // page_size, session=latest['session'],
                    effective_on=latest['effective_on'], phase=latest['phase'])
