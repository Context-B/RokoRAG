# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Opt-in listing SQL/migration checks against an isolated PostgreSQL database."""
import pytest
import os
from pathlib import Path
import unittest
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict

from app.services.document_listing_service import DocumentListingRepository, DocumentListingService, InvalidListingCursor
from shared.document_listing import DocumentListInput


@pytest.mark.postgres
@unittest.skipUnless(os.environ.get('PIPELINE_TEST_DATABASE_URL'), 'isolated PostgreSQL required')
class ListingPostgresTests(unittest.TestCase):
    def test_filters_pagination_expiry_and_fresh_authorization(self):
        """
        GIVEN the document listing PostgreSQL case configured with URL.
        WHEN self.fail() runs.
        THEN [r[0] for r in repo.candidates(request)] equals [UUID(int=i) for i in (1,
          2, 3)] and [d.document_id for d in first.results] equals [UUID(int=2)].
        """
        url = os.environ['PIPELINE_TEST_DATABASE_URL']
        if not conninfo_to_dict(url)['dbname'].startswith('rokorag_pipeline_test_'):
            self.fail('Only isolated rokorag_pipeline_test_ databases may be used')
        source = uuid4()
        root = f'/data/rokorag/sources/native/{source}'
        active, inactive = uuid4(), uuid4()
        with psycopg.connect(url) as connection:
            connection.execute('DROP SCHEMA IF EXISTS indexing CASCADE; DROP SCHEMA IF EXISTS crawl CASCADE')
            connection.execute('CREATE SCHEMA indexing; CREATE SCHEMA crawl')
            connection.execute('CREATE TABLE crawl.folders(id uuid PRIMARY KEY, is_active boolean NOT NULL)')
            connection.execute('CREATE TABLE indexing.documents(id uuid PRIMARY KEY, folder_id uuid, '
                               'file_name text, file_path text, status text)')
            migration = Path('deployment/sql/migrations/indexing/026_document_listing_cursors.sql').read_text()
            connection.execute(migration.split('-- migrate:down')[0])
            for name in ('036_document_extensions.sql', '037_collections.sql'):
                connection.execute(Path('deployment/sql/migrations/indexing', name).read_text().split('-- migrate:down')[0])
            connection.execute('INSERT INTO crawl.folders VALUES (%s,true),(%s,false)', (active, inactive))
            fixtures = [
                (1, active, 'Report%_!.txt', root + '/Folder/a.txt', 'indexed'),
                (2, active, 'Report%_!.txt', root + '/Folder/b.txt', 'indexed'),
                (3, active, 'Report%_!.txt', root + '/Folder/c.txt', 'indexed'),
                (4, active, 'ReportAA.txt', root + '/Folder/d.txt', 'indexed'),
                (5, active, 'Report%_!.txt', root + '/Folder-extra/e.txt', 'indexed'),
                (6, inactive, 'Report%_!.txt', root + '/Folder/f.txt', 'indexed'),
                (7, active, 'Report%_!.txt', root + '/Folder/g.txt', 'pending'),
            ]
            for ident, folder, name, path, status in fixtures:
                connection.execute('INSERT INTO indexing.documents VALUES (%s,%s,%s,%s,%s)',
                                   (UUID(int=ident), folder, name, path, status))
            connection.execute(Path('deployment/sql/migrations/indexing/028_document_ocr_requested.sql').read_text().split('-- migrate:down')[0])
            connection.execute('UPDATE indexing.documents SET ocr_requested=true WHERE id=%s', (UUID(int=2),))
            from tests.index_version_fixtures import searchable_fixture_views
            searchable_fixture_views(connection, chunks=False)
        repo = DocumentListingRepository(url)
        filters = dict(name_contains='REPORT%_!', path_prefix=root + '/folder/', limit=1)
        request = DocumentListInput(**filters)
        self.assertEqual([r[0] for r in repo.candidates(request)], [UUID(int=i) for i in (1, 2, 3)])
        auth = MagicMock(allow_all_documents=False)
        auth.authorize.return_value = [False, True, True]
        service = DocumentListingService(repo)
        first = service.list_authorized(request, 'token', auth)
        self.assertEqual([d.document_id for d in first.results], [UUID(int=2)])
        self.assertTrue(first.results[0].ocr_requested)
        self.assertIsNotNone(first.next_cursor)
        continuation = DocumentListInput(**filters, cursor=first.next_cursor)
        # Changes between pages do not require a snapshot. New candidates are checked.
        with psycopg.connect(url) as connection:
            connection.execute('DELETE FROM indexing.documents WHERE id=%s', (UUID(int=3),))
            connection.execute('INSERT INTO indexing.documents (id,folder_id,file_name,file_path,status) VALUES (%s,%s,%s,%s,%s)',
                (UUID(int=8), active, 'Report%_!.txt', root + '/Folder/new.txt', 'indexed'))
        auth.authorize.return_value = [True]
        second = service.list_authorized(continuation, 'new-token', auth)
        self.assertEqual([d.document_id for d in second.results], [UUID(int=8)])
        self.assertIsNone(second.results[0].ocr_requested)
        auth.validate.assert_called_with('new-token')
        self.assertIsNone(second.next_cursor)
        # Reusing a cursor never reuses a previous allow decision.
        auth.authorize.return_value = [False]
        self.assertEqual(service.list_authorized(continuation, 'other-token', auth).results, [])
        with self.assertRaises(InvalidListingCursor):
            repo.candidates(DocumentListInput(cursor=first.next_cursor, name_contains='changed'))
        with psycopg.connect(url) as connection:
            connection.execute("UPDATE indexing.document_listing_cursors SET expires_at=now()-interval '1 second'")
        with self.assertRaises(InvalidListingCursor):
            repo.candidates(continuation)
        repo.continuation(UUID(int=8), request)
        with psycopg.connect(url) as connection:
            self.assertEqual(connection.execute('SELECT count(*) FROM indexing.document_listing_cursors').fetchone()[0], 1)
