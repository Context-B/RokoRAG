# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Opt-in retrieval checks; destructive setup is restricted to isolated test databases."""
import pytest
import os
from pathlib import Path
import unittest
from unittest.mock import MagicMock
from uuid import uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict

from app.services.document_retrieval_service import (
    DocumentRetrievalRepository, DocumentRetrievalService, DocumentChanged, InvalidDocumentCursor, DocumentUnavailable,
)
from shared.document_retrieval import DocumentGetInput


@pytest.mark.postgres
@unittest.skipUnless(os.environ.get('PIPELINE_TEST_DATABASE_URL'), 'isolated PostgreSQL required')
class RetrievalPostgresTests(unittest.TestCase):
    def test_migration_paging_and_invalidated_cursors(self):
        """
        GIVEN the document retrieval PostgreSQL case configured with URL.
        WHEN conninfo_to_dict(url)['dbname'].startswith() runs.
        THEN conninfo_to_dict(url)['dbname'].startswith() is true and
          result.ocr_requested is absent.
        """
        url = os.environ['PIPELINE_TEST_DATABASE_URL']
        self.assertTrue(conninfo_to_dict(url)['dbname'].startswith('rokorag_pipeline_test_'))
        doc, folder, generation = uuid4(), uuid4(), uuid4()
        path = f'/data/rokorag/sources/native/{uuid4()}/file.txt'
        with psycopg.connect(url) as c:
            c.execute('DROP SCHEMA IF EXISTS indexing CASCADE; DROP SCHEMA IF EXISTS crawl CASCADE; '
                      'CREATE SCHEMA indexing; CREATE SCHEMA crawl')
            c.execute('CREATE TABLE crawl.folders(id uuid PRIMARY KEY,is_active boolean)')
            c.execute('CREATE TABLE indexing.documents(id uuid PRIMARY KEY,file_name text,file_path text,'
                      'embedding_generation_id uuid,folder_id uuid,status text)')
            c.execute('CREATE TABLE indexing.document_chunks(id uuid PRIMARY KEY,document_id uuid,'
                      'embedding_generation_id uuid,chunk_index integer,chunk_text text)')
            c.execute(Path('deployment/sql/migrations/indexing/027_document_retrieval_cursors.sql').read_text().split('-- migrate:down')[0])
            c.execute('INSERT INTO crawl.folders VALUES (%s,true)', (folder,))
            c.execute("INSERT INTO indexing.documents VALUES (%s,'file.txt',%s,%s,%s,'indexed')", (doc,path,generation,folder))
            for index, text in [(0,'A😀é' * 7),(2,''),(4,'same'),(5,'same')]:
                c.execute('INSERT INTO indexing.document_chunks VALUES (%s,%s,%s,%s,%s)', (uuid4(),doc,generation,index,text))
            c.execute('INSERT INTO indexing.document_chunks VALUES (%s,%s,%s,6,%s)', (uuid4(),doc,uuid4(),'old-generation'))
            c.execute(Path('deployment/sql/migrations/indexing/028_document_ocr_requested.sql').read_text().split('-- migrate:down')[0])
            from tests.index_version_fixtures import searchable_fixture_views
            searchable_fixture_views(c, chunks=True)
        repo = DocumentRetrievalRepository(url)
        service = DocumentRetrievalService(repo)
        auth = MagicMock(allow_all_documents=False)
        auth.authorize.return_value = [True]
        cursor, texts, first_cursor = None, [], None
        for _ in range(30):
            result = service.get_authorized(DocumentGetInput(document_id=doc,cursor=cursor,max_chars=4),'token',auth)
            self.assertIsNone(result.ocr_requested)
            texts.extend(s.text for s in result.segments)
            self.assertLessEqual(sum(len(s.text) for s in result.segments), 4)
            cursor = result.next_cursor
            first_cursor = first_cursor or cursor
            if cursor is None: break
        else: self.fail('Pagination did not terminate')
        self.assertEqual(''.join(texts), 'A😀é' * 7 + 'samesame')
        with self.assertRaises(InvalidDocumentCursor):
            repo.position(DocumentGetInput(document_id=uuid4(),cursor=first_cursor),generation)
        auth.authorize.return_value = [False]
        with self.assertRaises(DocumentUnavailable):
            service.get_authorized(DocumentGetInput(document_id=doc,cursor=first_cursor),'other-user',auth)
        auth.authorize.return_value = [True]
        with psycopg.connect(url) as c:
            c.execute('UPDATE indexing.documents SET embedding_generation_id=%s WHERE id=%s', (uuid4(),doc))
        with self.assertRaises(DocumentChanged):
            service.get_authorized(DocumentGetInput(document_id=doc,cursor=first_cursor),'token',auth)
        with psycopg.connect(url) as c:
            c.execute("UPDATE indexing.document_retrieval_cursors SET expires_at=now()-interval '1 second'")
        with self.assertRaises(InvalidDocumentCursor):
            repo.position(DocumentGetInput(document_id=doc,cursor=first_cursor),generation)
        repo.continuation(repo.document(doc), (0,0))
        with psycopg.connect(url) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM indexing.document_retrieval_cursors').fetchone()[0],1)
            c.execute('UPDATE crawl.folders SET is_active=false')
        with self.assertRaises(DocumentUnavailable):
            service.get_authorized(DocumentGetInput(document_id=doc),'token',auth)
