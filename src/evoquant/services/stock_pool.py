"""股票池在数据库中筛选分页，只统计当前页的行情。"""

import logging

from evoquant.domain import Market, utc_now
from evoquant.services.kline_completeness import latest_completed_session
from evoquant.services.timing_publication import daily_summary, publication_last_fill, read_publication
from evoquant.storage import PostgreSQLStore


LOGGER = logging.getLogger(__name__)


def _pool_snapshot() -> tuple[dict | None, dict, dict[str, str | None]]:
    expected = latest_completed_session(Market.US, utc_now())
    day = expected.isoformat() if expected else ''
    try:
        snapshot = read_publication()
        meta, states = daily_summary(snapshot, day)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        # 股票池和自选管理不依赖机器人发布是否成功。
        LOGGER.warning('读取正式机器人快照失败，股票池仅显示标的信息：%s', type(exc).__name__)
        meta, states = daily_summary(None, day)
        return None, dict(meta, unavailable=True), states
    return snapshot, meta, states


class StockPoolService:
    def __init__(self, store: PostgreSQLStore):
        self.store = store

    def page(self, *, page: int, page_size: int, market: Market | None, query: str, manual_only: bool = False,
             username: str = "", favorites_only: bool = False, include_signals: bool = False,
             history_only: bool = False, signal: str = "") -> dict:
        filters = ['i.tradable = 1']
        # 登录账号作为连接参数，收藏过滤和标记均在数据库分页前完成。
        source = 'instruments i LEFT JOIN instrument_favorites f ON f.market=i.market AND f.symbol=i.symbol AND f.username=?'
        params: list = [username]
        snapshot = timing = None
        extra_columns = extra_fields = ''
        order = 'i.market COLLATE "C" ASC, i.symbol COLLATE "C" ASC'
        if include_signals or history_only or signal:
            snapshot, timing, states = _pool_snapshot()
            # 将同一份快照的代码和信号作为参数传入，按市场和代码关联后再筛选、分页。
            source += (" LEFT JOIN unnest(?::text[], ?::text[]) AS h(symbol, signal)"
                       " ON i.market='US' AND i.symbol=h.symbol")
            params.extend([list(states), list(states.values())])
            extra_columns = ', h.symbol IS NOT NULL AS has_history, h.signal'
            extra_fields = ', i.has_history, i.signal'
            order = 'has_history DESC, ' + order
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
            if timing is None:
                total = int(conn.execute(f'SELECT COUNT(*) AS total FROM {source} {where}',
                                         tuple(params)).fetchone()['total'])
            else:
                groups = conn.execute(f"""SELECT h.signal, COUNT(*) AS n, COUNT(h.symbol) AS covered
                                          FROM {source} {where} GROUP BY h.signal""", tuple(params)).fetchall()
                counts = {row['signal']: row['n'] for row in groups if row['signal']}
                timing.update(covered=sum(row['covered'] for row in groups), counts=counts,
                              total=sum(row['n'] for row in groups))
                # 统计的是当前市场、自选和搜索范围，不随选中某个信号或翻页而缩小。
                if signal:
                    where += ' AND h.signal=?'
                    params.append(signal)
                    total = counts.get(signal, 0)
                elif history_only:
                    where += ' AND h.symbol IS NOT NULL'
                    total = timing['covered']
                else:
                    total = timing['total']
            rows = conn.execute(f'''
                WITH page_items AS MATERIALIZED (
                    SELECT i.*, (f.username IS NOT NULL) AS is_favorite{extra_columns} FROM {source} {where}
                    ORDER BY {order} LIMIT ? OFFSET ?
                )
                SELECT i.symbol, i.market, i.name, i.name_zh, i.exchange, i.currency,
                       i.sector, i.index_membership, i.tradable, i.lot_size,
                       {manual_sql} AS is_manual, i.is_favorite{extra_fields},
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
            if timing is not None:
                item['last_fill'] = (publication_last_fill(snapshot, item['symbol'])
                                     if snapshot and item['has_history'] else None)
        result = dict(items=items, total=total, page=page, page_size=page_size,
                      pages=(total + page_size - 1) // page_size)
        if timing is not None:
            result['timing'] = timing
        return result
