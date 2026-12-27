"""Codex 与后台共享的研究记录。只追加可公开的工作摘要和用户意见。"""
from typing import Any

from evoquant.domain import new_id, utc_now
from evoquant.storage import PostgresConnectionWrapper, PostgreSQLStore


class ResearchLog:
    def __init__(self, store: PostgreSQLStore):
        self.store = store

    def topics(self) -> list[dict[str, Any]]:
        with self.store.connection() as conn:
            rows = conn.execute("""
                SELECT id, title, updated_at, note_count AS count
                FROM research_topics ORDER BY updated_at DESC, id
            """).fetchall()
        return [dict(row) for row in rows]

    def create(self, title: str, content: str, author: str) -> dict[str, Any]:
        with self.store.connection() as conn:
            return create_topic(conn, title, content, author)

    def read(self, topic_id: str, after: int = 0) -> dict[str, Any]:
        with self.store.connection() as conn:
            topic = conn.execute("""
                SELECT id, title, updated_at, note_count AS count FROM research_topics WHERE id=?
            """, (topic_id,)).fetchone()
            if not topic:
                raise KeyError('研究课题不存在')
            # 固定上界，避免两次读取之间的并发留言导致游标与已读内容不一致。
            rows = conn.execute("""
                SELECT seq, kind, author, content, created_at, reply_to FROM research_notes
                WHERE topic_id=? AND seq>? AND seq<=? ORDER BY seq
            """, (topic_id, after, topic['count'])).fetchall()
        return {**dict(topic), 'notes': [dict(row) for row in rows]}

    def append(self, topic_id: str, kind: str, author: str, content: str,
               reply_to: int | None = None) -> dict[str, Any]:
        with self.store.connection() as conn:
            return append_note(conn, topic_id, kind, author, content, reply_to)


def create_topic(conn: PostgresConnectionWrapper, title: str, content: str, author: str) -> dict:
    if not title.strip() or not content.strip() or not author.strip():
        raise ValueError('标题、目标和作者不能为空')
    topic_id = new_id('topic')
    stamp = utc_now().isoformat()
    conn.execute("""
        INSERT INTO research_topics(id, title, created_at, updated_at, note_count)
        VALUES (?, ?, ?, ?, 1)
    """, (topic_id, title.strip(), stamp, stamp))
    conn.execute("""
        INSERT INTO research_notes(topic_id, seq, kind, author, content, created_at)
        VALUES (?, 1, 'goal', ?, ?, ?)
    """, (topic_id, author.strip(), content.strip(), stamp))
    return dict(id=topic_id, title=title.strip(), updated_at=stamp, count=1)


def append_note(conn: PostgresConnectionWrapper, topic_id: str, kind: str, author: str,
                content: str, reply_to: int | None = None) -> dict:
    if not all(text.strip() for text in (kind, author, content)):
        raise ValueError('记录类型、作者和正文不能为空')
    # 同一课题的并发记录串行取得序号。网页和本机命令共用事务。
    topic = conn.execute("""
        SELECT note_count FROM research_topics WHERE id=? FOR UPDATE
    """, (topic_id,)).fetchone()
    if not topic:
        raise KeyError('研究课题不存在')
    seq = topic['note_count'] + 1
    if reply_to is not None and not 1 <= reply_to < seq:
        raise ValueError('请引用本课题内已有的记录')
    stamp = utc_now().isoformat()
    conn.execute("""
        UPDATE research_topics SET updated_at=?, note_count=? WHERE id=?
    """, (stamp, seq, topic_id))
    note = conn.execute("""
        INSERT INTO research_notes(topic_id, seq, kind, author, content, created_at, reply_to)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        RETURNING seq, kind, author, content, created_at, reply_to
    """, (topic_id, seq, kind.strip(), author.strip(), content.strip(), stamp, reply_to)).fetchone()
    return dict(note)
