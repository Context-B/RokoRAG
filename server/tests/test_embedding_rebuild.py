# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Embedding changes must stage work without changing the searchable profile."""
import unittest
import json
from uuid import uuid4
from unittest.mock import MagicMock, patch

from console.services.embedding_profile_service import EmbeddingProfileService


class LocalRebuildRequestTests(unittest.TestCase):
    def test_stored_chunks_send_document_context_for_each_batch(self):
        """
        GIVEN the embedding rebuild case configured with profile and conn.
        WHEN str() runs.
        THEN context['generation_id'] equals str() and context['file_path'] equals
          '/documents/example.pdf'.
        """
        from app.services.embedding_rebuild_service import EmbeddingRebuildService
        job_id, document_id, source_generation, result_generation, index_id = [uuid4() for _ in range(5)]
        profile = {'route_type': 'local_fastembed', 'model_reference': 'test-model',
                   'vector_dimensions': 2, 'embedding_batch_size': 1,
                   'preparation': {'preparation_id': 'test-preparation'}}
        conn = MagicMock()
        conn.execute.side_effect = [
            MagicMock(fetchone=lambda: None),
            MagicMock(fetchone=lambda: ('/documents/example.pdf',)),
            MagicMock(fetchone=lambda: ('/documents/example.pdf', uuid4())),
            MagicMock(fetchall=lambda: [('first chunk',), ('second chunk',)]),
        ]
        payloads = []

        def respond(request, **kwargs):
            payload = json.loads(request.data)
            context = payload['context']
            # Enforce the required FastEmbed context fields at the HTTP boundary.
            self.assertEqual(context['generation_id'], str(result_generation))
            self.assertEqual(context['file_path'], '/documents/example.pdf')
            self.assertEqual(context['chunk_index'], len(payloads))
            self.assertEqual(context['chunk_count'], 1)
            self.assertTrue(context['embedding_request_id'])
            payloads.append(payload)
            response = MagicMock()
            response.__enter__.return_value.read.return_value = b'{"embeddings": [[0.1, 0.2]]}'
            return response

        with patch('app.services.embedding_rebuild_service.read_limit_mb', return_value=100), \
             patch('app.services.embedding_rebuild_service.validate_profile'), \
             patch.object(EmbeddingRebuildService, '_file_exists', return_value=True), \
             patch('app.services.embedding_rebuild_service.prepare_chunks', side_effect=lambda source, *args: source), \
             patch('app.services.embedding_rebuild_service.write_chunk') as write, \
             patch('app.services.embedding_rebuild_service.finish_document') as finish, \
             patch('app.services.embedding_overflow.EmbeddingOverflowStats'), \
             patch('app.services.pipeline_steps.urlopen', side_effect=respond), \
             patch('app.services.pipeline_steps._iter_parsed_chunks') as parse:
            EmbeddingRebuildService()._process(conn,
                (job_id, profile, index_id, 'reindex', False, False),
                (document_id, source_generation, result_generation, 0))
        self.assertEqual([p['texts'] for p in payloads], [['first chunk'], ['second chunk']])
        self.assertEqual(write.call_count, 2)
        finish.assert_called_once_with(conn, index_id, document_id, result_generation)
        parse.assert_not_called()


class EmbeddingRebuildSelectionTests(unittest.TestCase):
    target = {'route_type': 'cloud_bifrost', 'model_reference': 'new-model',
              'vector_dimensions': 768, 'embedding_batch_size': 32}

    def test_changed_model_stages_corpus_and_preserves_active_selection(self):
        """
        GIVEN the embedding rebuild case configured with connection.
        WHEN EmbeddingProfileService('test')._stage_change() runs.
        THEN changed model stages corpus and preserves active selection.
        """
        connection = MagicMock()
        connection.execute.side_effect = [
            MagicMock(fetchone=lambda: ('cloud_bifrost', 'old-model', None, 768, None, 400)),
            MagicMock(fetchone=lambda: (False,)),
        ]
        with patch.object(EmbeddingProfileService, 'count_indexed_documents', return_value=2), \
             patch('console.services.embedding_profile_service.psycopg.connect') as connect, \
             patch('app.services.embedding_preparation.resolve_preparation',
                   return_value={'generation_preparation_id': 'new-preparation'}), \
             patch('app.services.embedding_rebuild_service.EmbeddingRebuildService') as rebuild:
            connect.return_value.__enter__.return_value = connection
            staged = EmbeddingProfileService('test')._stage_change(self.target)
        self.assertTrue(staged)
        rebuild.return_value.schedule.assert_called_once_with(self.target)
        self.assertFalse(any('UPDATE ai.embedding_profiles' in call.args[0]
                             for call in connection.execute.call_args_list))

    def test_batch_size_only_change_does_not_rebuild(self):
        """
        GIVEN the embedding rebuild case configured with connection.
        WHEN EmbeddingProfileService('test')._stage_change() runs.
        THEN batch size only change does not rebuild.
        """
        connection = MagicMock()
        connection.execute.side_effect = [
            MagicMock(fetchone=lambda: ('cloud_bifrost', 'new-model', None, 768, None, 400)),
            MagicMock(fetchone=lambda: (False,)),
        ]
        with patch.object(EmbeddingProfileService, 'count_indexed_documents', return_value=2), \
             patch('console.services.embedding_profile_service.psycopg.connect') as connect, \
             patch('app.services.embedding_preparation.resolve_preparation',
                   return_value={'generation_preparation_id': 'current'}), \
             patch('app.services.embedding_rebuild_service.EmbeddingRebuildService') as rebuild:
            connect.return_value.__enter__.return_value = connection
            self.assertFalse(EmbeddingProfileService('test')._stage_change(self.target))
        rebuild.return_value.schedule.assert_not_called()

    def test_preparation_change_rebuilds_same_model(self):
        """
        GIVEN the embedding rebuild case configured with connection.
        WHEN EmbeddingProfileService('test')._stage_change() runs.
        THEN EmbeddingProfileService('test')._stage_change() is true and
          rebuild.return_value.schedule receives the expected call.
        """
        connection = MagicMock()
        connection.execute.side_effect = [
            MagicMock(fetchone=lambda: ('cloud_bifrost', 'new-model', None, 768, None, 400)),
            MagicMock(fetchone=lambda: (True,)),
        ]
        with patch.object(EmbeddingProfileService, 'count_indexed_documents', return_value=2), \
             patch('console.services.embedding_profile_service.psycopg.connect') as connect, \
             patch('app.services.embedding_preparation.resolve_preparation',
                   return_value={'generation_preparation_id': 'changed'}), \
             patch('app.services.embedding_rebuild_service.EmbeddingRebuildService') as rebuild:
            connect.return_value.__enter__.return_value = connection
            self.assertTrue(EmbeddingProfileService('test')._stage_change(self.target))
        rebuild.return_value.schedule.assert_called_once_with(self.target)
