"""Opt-in counters test against a disposable database only."""
import pytest
import os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import unittest

import psycopg
from psycopg.conninfo import conninfo_to_dict
from shared.embedding_overflow_stats import EmbeddingOverflowStats


@pytest.mark.postgres
@unittest.skipUnless(os.environ.get('OVERFLOW_TEST_DATABASE_URL'), 'requires isolated test database')
class OverflowCountersPostgresTests(unittest.TestCase):
    def test_concurrent_counts_and_reset_fences_inflight_batches(self):
        """
        GIVEN the embedding overflow PostgreSQL case configured with URL.
        WHEN conninfo_to_dict() runs.
        THEN concurrent counts and reset fences inflight batches.
        """
        url = os.environ['OVERFLOW_TEST_DATABASE_URL']
        self.assertEqual(conninfo_to_dict(url)['dbname'], 'rokorag_overflow_test')
        migration = Path('deployment/sql/migrations/indexing/030_embedding_overflow_stats.sql').read_text()
        up, down = migration.split('-- migrate:down')
        with psycopg.connect(url) as conn:
            conn.execute('CREATE SCHEMA IF NOT EXISTS indexing')
            conn.execute(up)
        try:
            stats = EmbeddingOverflowStats(url)
            initial = stats.snapshot()
            self.assertEqual(initial['percentage'], 0)
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(lambda _: stats.record(initial['epoch'], 10, 2), range(12)))
            current = stats.snapshot()
            self.assertEqual((current['attempted'], current['oversized'], current['percentage']), (120, 24, 20))
            stats.reset()
            stats.record(initial['epoch'], 100, 50)  # Old in-flight work must not reappear.
            reset = stats.snapshot()
            self.assertEqual((reset['attempted'], reset['oversized']), (0, 0))
            stats.record(reset['epoch'], 4, 1)
            self.assertEqual(stats.snapshot()['percentage'], 25)
        finally:
            with psycopg.connect(url) as conn:
                conn.execute(down)
