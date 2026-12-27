"""将线上成分观测与已核实的历史清单分开保存，禁止按当前分类回填过去。"""
from __future__ import annotations

import os
from pathlib import Path
from tempfile import TemporaryDirectory

from evoquant.domain import Market, new_id, utc_now
from evoquant.storage import (
    PostgresConnectionWrapper, PostgresCursorWrapper, PostgreSQLStore, dumps, loads,
)


def record_observation(conn: PostgresConnectionWrapper, market: Market,
                       now: str, *, before: bool) -> None:
    """首次升级捕获旧主档，其后仅记录新名单。资料缺失的值保持原样。"""
    if before and conn.execute("""
            SELECT 1 FROM universe_snapshots WHERE market=? AND kind='observed' LIMIT 1
            """, (market.value,)).fetchone():
        return
    rows = conn.execute("""
        SELECT i.symbol, i.index_membership, i.sector, i.name, i.exchange,
               d.listing_date AS listed_on, d.source AS listing_source,
               d.checked_at AS listing_checked_at
        FROM instruments i LEFT JOIN instrument_listing_dates d USING (market, symbol)
        WHERE i.market=? AND i.tradable=1 AND i.index_membership<>''
        ORDER BY i.symbol
    """, (market.value,)).fetchall()
    if not rows and before:
        return
    kind = 'prior' if before else 'observed'
    snapshot = dict(market=market.value, kind=kind, recorded_at=now,
                    members=[dict(row) for row in rows])
    conn.execute("""
        INSERT INTO universe_snapshots(market, kind, revision, recorded_at, payload)
        VALUES (?, ?, ?, ?, ?)
    """, (market.value, kind, new_id('snapshot'), now, dumps(snapshot)))


def import_history(store: PostgreSQLStore, path: Path, market: Market) -> int:
    """导入节选或整段历史，修订需使用新的实际可知日，任一冲突回滚整批。"""
    from evoquant.warehouse.universe import read_snapshots

    inserted = 0
    now = utc_now().isoformat()
    with store.connection() as conn:
        writer = conn.cursor()
        writer.execute("SELECT pg_advisory_xact_lock(hashtext(?))",
                       (f'evoquant:history:{market.value}',))
        for record in read_snapshots(path, market.value):
            key = f'{record.effective_on}/{record.known_on}'
            record.members.sort(key=lambda item: item.symbol)
            payload = dumps(record.model_dump(mode='json', exclude_none=True))
            writer.execute("""
                INSERT INTO universe_snapshots(market, kind, revision, recorded_at, payload)
                VALUES (?, 'historical', ?, ?, ?) ON CONFLICT DO NOTHING
            """, (market.value, key, now, payload))
            if writer.rowcount:
                inserted += 1
                continue
            row = writer.execute("""
                SELECT payload FROM universe_snapshots
                WHERE market=? AND kind='historical' AND revision=?
            """, (market.value, key)).fetchone()
            if row['payload'] != payload:
                raise ValueError(f'{key} 已有冲突快照，须按实际首次可知日提供修订')
        # 分批导入也要保持证券与冻结行情列一一对应，避免后续导出整段历史失败。
        if inserted and writer.execute("""
            WITH series AS (
                SELECT DISTINCT member->>'security_id' AS security_id,
                       COALESCE(member->>'series_symbol', member->>'symbol') AS ticker
                FROM universe_snapshots u
                CROSS JOIN LATERAL jsonb_array_elements(u.payload::jsonb->'members') AS m(member)
                WHERE u.market=? AND u.kind='historical'
            )
            SELECT COUNT(*) <> COUNT(DISTINCT security_id)
                OR COUNT(*) <> COUNT(DISTINCT ticker) AS conflict FROM series
        """, (market.value,)).fetchone()['conflict']:
            raise ValueError('证券身份与已有历史行情列冲突，整批未导入')
    return inserted


def export_history(store: PostgreSQLStore, path: Path, market: Market, *,
                   observations: bool = False) -> int:
    """临时写出后再发布，拒绝覆盖现有文件。观测值只能单独导出。"""
    from evoquant.warehouse.universe import read_snapshots

    kinds = ['prior', 'observed'] if observations else ['historical']
    count = 0
    with TemporaryDirectory(dir=path.parent) as tmp:
        output = Path(tmp) / 'history.jsonl'
        with store.connection() as conn, output.open('x', encoding='utf-8') as stream:
            with conn.raw_conn.cursor(name=new_id('snapshots')) as raw:
                PostgresCursorWrapper(raw).execute("""
                    SELECT payload FROM universe_snapshots WHERE market=? AND kind=ANY(?)
                    ORDER BY CASE WHEN kind='historical' THEN revision ELSE recorded_at END,
                             CASE WHEN kind='prior' THEN 0 ELSE 1 END, revision
                """, (market.value, kinds))
                raw.itersize = 16
                for (payload,) in raw:
                    stream.write(dumps(loads(payload)) + '\n')
                    count += 1
        if not count:
            raise ValueError('该市场没有对应类型的快照')
        if not observations:
            # 合并多次导入后再次校验跨批次的证券身份映射。
            for _ in read_snapshots(output, market.value):
                pass
        os.link(output, path)
    return count
