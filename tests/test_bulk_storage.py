import pytest
from evoquant.storage import PostgreSQLStore, PostgresCursorWrapper


class CountQueries:
    def __init__(self, raw):
        self.raw = raw
        self.round_trips = 0

    def execute(self, sql, params=None):
        self.round_trips += 1
        return self.raw.execute(sql, params)

    def executemany(self, sql, rows):
        rows = list(rows)
        self.round_trips += len(rows)
        return self.raw.executemany(sql, rows)

    def __getattr__(self, key):
        return getattr(self.raw, key)


def test_bulk_writes_use_one_round_trip_and_keep_values_parameterized():
    store = PostgreSQLStore()
    text = "literal '; DROP TABLE instruments; -- ?"
    with store.connection() as conn:
        conn.execute('CREATE TABLE bulk_fixture (id TEXT PRIMARY KEY, entity_id TEXT NOT NULL)')
        recorder = CountQueries(conn.cursor().raw_cursor)
        PostgresCursorWrapper(recorder).executemany(
            'INSERT INTO bulk_fixture VALUES (?, ?)',
            [(str(i), text) for i in range(20)],
        )
        assert recorder.round_trips == 1
        rows = conn.execute('SELECT entity_id FROM bulk_fixture').fetchall()
        assert len(rows) == 20 and all(row['entity_id'] == text for row in rows)


def test_failed_bulk_write_rolls_back_and_connection_can_be_reused():
    store = PostgreSQLStore()
    with store.connection() as conn:
        conn.execute('CREATE TABLE bulk_fixture (id TEXT PRIMARY KEY, entity_id TEXT NOT NULL)')
    with pytest.raises(Exception, match='duplicate key'):
        with store.connection() as conn:
            conn.executemany('INSERT INTO bulk_fixture VALUES (?, ?)',
                             [('duplicate', 'test')] * 2)
    with store.connection() as conn:
        assert conn.execute('SELECT COUNT(*) AS count FROM bulk_fixture').fetchone()['count'] == 0
