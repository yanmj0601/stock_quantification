"""模拟运行中的站内提醒。同一问题连续发生时更新次数，恢复后保留历史。"""
from evoquant.domain import new_id, utc_now
from evoquant.services.research_log import create_topic
from evoquant.storage import PostgresConnectionWrapper, PostgreSQLStore, loads


def _record(conn: PostgresConnectionWrapper, account: str, kind: str, problem: str | None,
            stamp: str) -> None:
    if not problem:
        conn.execute("""UPDATE paper_alerts SET resolved_at=?
                        WHERE account_id=? AND kind=? AND resolved_at IS NULL""", (stamp, account, kind))
        return
    conn.execute("""INSERT INTO paper_alerts
                        (id,account_id,kind,message,occurrences,opened_at,updated_at)
                    VALUES (?,?,?,?,1,?,?)
                    ON CONFLICT (account_id,kind) WHERE resolved_at IS NULL DO UPDATE
                    SET occurrences=paper_alerts.occurrences+1, message=excluded.message,
                        updated_at=excluded.updated_at""",
                 (new_id('alert'), account, kind, problem, stamp, stamp))


def observe(conn: PostgresConnectionWrapper, account: str, status: str,
            message: str, day: dict | None = None) -> None:
    stamp = utc_now().isoformat()
    # 正在正常同步不属于行情缺口。暂停时保留尚未解决的盈亏风险。
    if status == 'paused':
        conn.execute("""UPDATE paper_alerts SET resolved_at=? WHERE account_id=? AND resolved_at IS NULL
                        AND kind IN ('failure','missing')""", (stamp, account))
        return
    if status in ('waiting', 'error') or day:
        missing = status == 'waiting' and message not in ('等待本市场的日线同步结束', '等待收盘复核结束',
                                                           '等待交易日收盘')
        _record(conn, account, 'failure', message if status == 'error' else None, stamp)
        _record(conn, account, 'missing', message if missing else None, stamp)
    if not day:
        return
    row = conn.execute("""SELECT definition, (SELECT MAX(equity) FROM paper_days WHERE account_id=?) AS peak
                          FROM paper_accounts WHERE id=?""", (account, account)).fetchone()
    capital = loads(row['definition'])['capital']
    drawdown = day['equity'] / max(row['peak'] or capital, capital) - 1
    gap = day['equity'] / capital - day['benchmark']
    for kind, label, value, limit in (
        ('loss', '单日收益', day['daily_return'], -0.05),
        ('drawdown', '当前回撤', drawdown, -0.10),
        ('relative', '累计收益减基准收益', gap, -0.10),
    ):
        problem = None
        if value <= limit + 1e-12:
            unit = ' 个百分点' if kind == 'relative' else '%'
            problem = f"{day['session']} {label} {value * 100:.2f}{unit}，提醒线 {limit * 100:g}{unit}"
        _record(conn, account, kind, problem, stamp)


def recent_alerts(conn: PostgresConnectionWrapper, account: str) -> list[dict]:
    rows = conn.execute("""SELECT id,kind,occurrences,message,opened_at,updated_at,resolved_at,topic_id
                           FROM paper_alerts WHERE account_id=?
                           ORDER BY (resolved_at IS NULL) DESC, updated_at DESC, id LIMIT 20""",
                        (account,)).fetchall()
    return [dict(row) for row in rows]


def investigate(store: PostgreSQLStore, key: str, alert_id: str, author: str) -> str:
    with store.connection() as conn:
        row = conn.execute("""
            SELECT a.*, p.definition, p.last_session FROM paper_alerts a
            JOIN paper_accounts p ON a.account_id=p.id
            WHERE a.id=? AND p.strategy_key=? FOR UPDATE OF a
        """, (alert_id, key)).fetchone()
        if not row:
            raise KeyError('此策略无该提醒')
        if row['topic_id']:
            return row['topic_id']
        spec = loads(row['definition'])
        title = f"复盘 {spec['name']} · {row['message']}"[:180]
        goal = (f"模拟策略 {key} v{spec['version']} · 账户 {row['account_id']} · 提醒 {alert_id}\n"
                f"首次记录 {row['opened_at']}，最近记录 {row['updated_at']}，共 {row['occurrences']} 次。\n"
                f"最近成功日 {row['last_session'] or '尚未入账'}。{row['message']}\n"
                f"先用 uv run python tools/research_log.py feedback {key} 核对模拟账本与费用，"
                "找出可验证的原因，提出对照实验。未经授权不调整运行状态或发布新策略。")
        topic = create_topic(conn, title, goal, author)
        conn.execute('UPDATE paper_alerts SET topic_id=? WHERE id=?', (topic['id'], alert_id))
        return topic['id']
