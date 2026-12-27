"""模拟账户只读视图。历史日按日期取快照，汇总曲线与成交限于同一个检查点。"""
from datetime import date

from evoquant.services.paper_runtime import definition
from evoquant.services.paper_alerts import recent_alerts
from evoquant.storage import PostgreSQLStore, dumps, loads
from evoquant.strategies import CATALOG


class PaperReports:
    def __init__(self, store: PostgreSQLStore):
        self.store = store

    def accounts(self) -> list[dict]:
        with self.store.connection() as conn:
            stored = {row['strategy_key']: dict(row) for row in conn.execute("""
                SELECT a.*,d.equity,d.daily_return,
                       (SELECT count(*) FROM paper_alerts b WHERE b.account_id=a.id
                        AND b.resolved_at IS NULL) AS open_alerts
                FROM paper_accounts a LEFT JOIN paper_days d
                ON d.account_id=a.id AND d.session=a.last_session ORDER BY a.strategy_key
            """).fetchall()}
        items = []
        for key in dict.fromkeys([*CATALOG, *stored]):
            row = stored.get(key, {})
            current = definition(CATALOG[key]) if key in CATALOG else None
            config = loads(row['definition']) if row else current
            available = current is not None and dumps(current) == dumps(config)
            items.append(dict(**config, account_id=row.get('id'), available=available,
                              enabled=row.get('enabled', False), status=row.get('status', 'paused'),
                              message=row.get('message', ''), last_session=row.get('last_session'),
                              checked_at=row.get('checked_at'), changed_at=row.get('changed_at'),
                              changed_by=row.get('changed_by'), equity=row.get('equity') or config['capital'],
                              daily_return=row.get('daily_return'), open_alerts=row.get('open_alerts', 0)))
        return items

    def account(self, key: str) -> dict:
        for entry in self.accounts():
            if entry['key'] == key:
                return entry
        raise KeyError('策略不存在')

    def detail(self, key: str, session: date | None, symbol: str | None) -> dict:
        account = self.account(key)
        if symbol and symbol not in account['symbols']:
            raise ValueError('标的不在策略范围内')
        last = account['last_session']
        requested = session.isoformat() if session else last
        if requested and (not last or requested > last):
            raise KeyError('没有该日快照')
        result = dict(account=account, day=None, curve=[], fills=[], candles=[], metrics=None)
        with self.store.connection() as conn:
            result['alerts'] = recent_alerts(conn, account['account_id']) if account['account_id'] else []
            if not last:
                return result
            row = conn.execute("""SELECT snapshot,recorded_at FROM paper_days
                                  WHERE account_id=? AND session=?""",
                               (account['account_id'], requested)).fetchone()
            if not row:
                raise KeyError('没有该日快照')
            result['day'] = dict(**loads(row['snapshot']), recorded_at=row['recorded_at'])
            rows = conn.execute("""
                SELECT session,equity,daily_return,benchmark,snapshot::json->'fills' AS fills,
                       CASE WHEN ?::text IS NOT NULL THEN snapshot::json->'bars'->?::text END AS candle
                FROM paper_days WHERE account_id=? AND session<=? ORDER BY session
            """, (symbol, symbol, account['account_id'], last)).fetchall()
        peak, drawdown, turnover = account['capital'], 0, 0
        for item in rows:
            equity = item['equity']
            peak = max(peak, equity)
            drawdown = min(drawdown, equity / peak - 1)
            result['curve'].append(dict(session=item['session'], equity=equity,
                                        daily_return=item['daily_return'], benchmark=item['benchmark']))
            result['fills'].extend(item['fills'])
            turnover += sum(trade['amount'] for trade in item['fills'])
            if item['candle']:
                result['candles'].append(item['candle'])
        sells = [f['profit'] for f in result['fills'] if f['profit'] is not None]
        wins, losses = [p for p in sells if p > 0], [-p for p in sells if p < 0]
        n = len(rows) - 1
        result['metrics'] = dict(
            drawdown=drawdown, turnover=turnover,
            annualized=(account['equity'] / account['capital']) ** (252 / n) - 1 if n >= 20 else None,
            win_rate=len(wins) / len(sells) if sells else None,
            payoff=(sum(wins) / len(wins)) / (sum(losses) / len(losses)) if wins and losses else None)
        return result

    def feedback(self, key: str) -> dict:
        """只返回诊断需要的账户摘要、最近日报、成交和提醒。"""
        report = self.detail(key, None, None)
        day = report['day']
        return dict(account=report['account'], metrics=report['metrics'], alerts=report['alerts'],
                    recent_days=report['curve'][-30:], recent_fills=report['fills'][-30:],
                    pending=day['orders'] if day else [], positions=day['positions'] if day else {},
                    notices=day['notices'] if day else [])
