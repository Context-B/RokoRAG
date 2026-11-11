"""Persistent global indexing counters, fenced against concurrent resets."""
import os
import psycopg


class EmbeddingOverflowStats:
    def __init__(self, database_url=None):
        self.database_url = database_url or os.environ['DATABASE_URL']

    def snapshot(self):
        with psycopg.connect(self.database_url, connect_timeout=3) as conn:
            row = conn.execute('SELECT epoch, attempted, oversized, reset_at '
                               'FROM indexing.embedding_overflow_stats WHERE singleton').fetchone()
        return dict(epoch=row[0], attempted=row[1], oversized=row[2], reset_at=row[3],
                    percentage=100 * row[2] / row[1] if row[1] else 0)

    def record(self, epoch, attempted, oversized):
        with psycopg.connect(self.database_url, connect_timeout=3) as conn:
            conn.execute('UPDATE indexing.embedding_overflow_stats SET attempted=attempted+%s, '
                         'oversized=oversized+%s WHERE singleton AND epoch=%s',
                         (attempted, oversized, epoch))

    def reset(self):
        with psycopg.connect(self.database_url, connect_timeout=3) as conn:
            conn.execute('UPDATE indexing.embedding_overflow_stats SET epoch=epoch+1, '
                         'attempted=0, oversized=0, reset_at=now() WHERE singleton')
