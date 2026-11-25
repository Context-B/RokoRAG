"""Exercise the model source store and embedding profiles against migrated PostgreSQL.

Pytest runs ModelSourceStoreTests. The fixture resets schemas and writes test
data only in the dedicated rokorag_source_test database.
"""

# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import pytest
import os
from pathlib import Path
from uuid import uuid4
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from console.services.embedding_profile_service import EmbeddingProfileService, EmbeddingProfileError
from shared.model_sources import ModelSource, ModelSourceStore, ModelSourceError
from console.services.bifrost_model_service import BifrostModelService, BifrostModelInput, BifrostModelError


@pytest.mark.postgres
@unittest.skipUnless(os.environ.get('MODEL_SOURCE_TEST_DATABASE_URL'), 'isolated source PostgreSQL required')
class ModelSourceStoreTests(unittest.TestCase):
    """Verify persistence and credential lifecycle against the deployed schema."""

    @classmethod
    def setUpClass(cls):
        """Rebuild the dedicated test database schemas in migration order."""
        cls.store = ModelSourceStore(os.environ['MODEL_SOURCE_TEST_DATABASE_URL'])
        if cls.store.query('SELECT current_database() AS name')[0]['name'] != 'rokorag_source_test':
            raise RuntimeError('Use the dedicated rokorag_source_test database for destructive fixtures.')
        cls.store.query('DROP SCHEMA IF EXISTS indexing, ai, crawl CASCADE', fetch=False)
        cls.store.query('CREATE EXTENSION IF NOT EXISTS vector', fetch=False)
        migrations = Path('deployment/sql/migrations')
        crawl_bootstrap = migrations / 'crawl' / '001_app_schema.sql'
        cls.store.query(crawl_bootstrap.read_text(encoding='utf-8').split('-- migrate:down')[0], fetch=False)
        # Indexing migration 039 renames the AI embedding profile fields after
        # earlier indexing migrations have read their legacy names.
        for schema in ('ai', 'indexing'):
            for migration in sorted((migrations / schema).glob('*.sql')):
                cls.store.query(migration.read_text(encoding='utf-8').split('-- migrate:down')[0], fetch=False)

    def setUp(self):
        stage = patch.object(EmbeddingProfileService, '_stage_change', return_value=False)
        stage.start()
        self.addCleanup(stage.stop)
        guard = patch.object(EmbeddingProfileService, '_guard_direct_change')
        guard.start()
        self.addCleanup(guard.stop)
        latest = patch('app.services.embedding_rebuild_service.EmbeddingRebuildService.latest', return_value=None)
        latest.start()
        self.addCleanup(latest.stop)
        count = patch.object(EmbeddingProfileService, 'count_indexed_documents', return_value=0)
        count.start()
        self.addCleanup(count.stop)
        for name in ('shared.cloud_embedding_policy.cloud_preparation',
                     'console.services.fastembed_model_service.FastEmbedModelService.resolve_preparation',
                     'console.services.bifrost_model_service.BifrostModelService.from_environment'):
            dependency = patch(name)
            dependency.start()
            self.addCleanup(dependency.stop)
        self.store.query('DELETE FROM ai.embedding_profiles', fetch=False)
        self.store.query('DELETE FROM ai.model_deployments', fetch=False)
        self.store.query('DELETE FROM ai.model_sources', fetch=False)
        self.source = ModelSource(str(uuid4()), 'local', 'http://llm:8000/v1', local_name='Local test server')
        self.store.save(self.source)

    def test_credential_epoch_invalidation_and_run_lifecycle(self):
        """
        GIVEN the model source store case configured with job ID and key.
        WHEN self.store.credential_cache_states() runs.
        THEN self.store.credential_cache_states([key])[key] equals 0 and
          self.store.credential_cache_states() equals {}.
        """
        job_id = str(uuid4())
        self.source.credential_id = str(uuid4())
        self.store.save(self.source)
        self.store.query(
            "INSERT INTO indexing.bulk_index_jobs(id, run_number, mode, status, roots, glob_patterns) "
            "VALUES (%s, 1, 'force', 'running', '[]', '[]')",
            (job_id,),
            fetch=False,
        )
        key = (job_id, 1, self.source.credential_id, self.source.endpoint)
        self.assertEqual(self.store.credential_cache_states([key])[key], 0)
        with self.store.credential_update(self.source.credential_id, self.source.endpoint):
            self.assertEqual(self.store.credential_cache_states([key]), {})
        revision = self.store.credential_cache_states([key])[key]
        self.assertGreater(revision, 0)
        with self.assertRaisesRegex(RuntimeError, 'uncertain'):
            with self.store.credential_update(self.source.credential_id, self.source.endpoint):
                raise RuntimeError('uncertain Native result')
        self.assertEqual(self.store.credential_cache_states([key]), {})
        with self.store.credential_update(self.source.credential_id, self.source.endpoint):
            pass
        self.assertGreater(self.store.credential_cache_states([key])[key], revision)
        for status in ('cancelled', 'completed', 'failed'):
            self.store.query('UPDATE indexing.bulk_index_jobs SET status=%s WHERE id=%s', (status,job_id), fetch=False)
            self.assertEqual(self.store.credential_cache_states([key]), {})
        self.store.query("UPDATE indexing.bulk_index_jobs SET status='running',provider_paused=true WHERE id=%s", (job_id,), fetch=False)
        self.assertEqual(self.store.credential_cache_states([key]), {})
        self.store.query("UPDATE indexing.bulk_index_jobs SET provider_paused=false,run_number=2 WHERE id=%s", (job_id,), fetch=False)
        self.assertEqual(self.store.credential_cache_states([key]), {})

    def test_embedding_profiles_save_update_and_load_on_current_schema(self):
        """
        GIVEN the model source store case configured with profiles and cloud.
        WHEN profiles.get_cloud_selection() runs.
        THEN profiles.get_cloud_selection().embedding_batch_size equals 64 and
          profiles.get_cloud_selection().vector_dimensions equals 768.
        """
        from app.dataservices.embedding_profile_service import EmbeddingProfileService as Reader

        profiles = EmbeddingProfileService(self.store.database_url)
        cloud = SimpleNamespace(model_id=str(uuid4()), model_name='embedding', bifrost_params={'model':'openai/text-embedding-3-small'})
        profiles.set_cloud_selection(cloud, 1536)
        self.assertEqual(profiles.get_cloud_selection().embedding_batch_size, 64)
        profiles.set_cloud_selection(cloud, 768, 32)
        self.assertEqual(profiles.get_cloud_selection().vector_dimensions, 768)
        self.assertEqual(profiles.get_cloud_selection().embedding_batch_size, 32)
        profiles.set_local_selection('local-model', 384)
        self.assertEqual(profiles.get_local_selection().embedding_batch_size, 8)
        profiles.set_local_selection('local-model', 768, 96)
        self.assertEqual(profiles.get_active_route(), 'local_fastembed')
        with patch('app.dataservices.embedding_profile_service.settings', SimpleNamespace(database_url=self.store.database_url)):
            profile = Reader().get_active_profile()
            self.assertEqual(profile.fastembed_model_name, 'local-model')
            self.assertEqual(profile.vector_dimensions, 768)
            self.assertEqual(profile.embedding_batch_size, 96)
            profiles.set_active_route('cloud_bifrost')
            self.assertEqual(Reader().get_active_profile().bifrost_model_id, cloud.model_id)

    def test_clear_missing_cloud_model_preserves_local_selection(self):
        """
        GIVEN the model source store case configured with profiles and cloud.
        WHEN profiles.get_model_usage() runs.
        THEN clear missing cloud model preserves local selection.
        """
        profiles = EmbeddingProfileService(self.store.database_url)
        cloud = SimpleNamespace(model_id=str(uuid4()), model_name='missing', bifrost_params={'model':'openai/text-embedding-3-small'})
        profiles.set_cloud_selection(cloud, 1536)
        profiles.set_local_selection('local-model', 384)
        self.assertTrue(profiles.get_model_usage(cloud.model_id))
        profiles.clear_cloud_selection(cloud.model_id)
        self.assertIsNone(profiles.get_cloud_selection())
        self.assertEqual(profiles.get_model_usage(cloud.model_id), [])
        self.assertEqual(profiles.get_active_route(), 'local_fastembed')

    def test_manual_chunk_size_round_trips_to_worker_profile(self):
        """
        GIVEN the model source store case configured with profiles and cloud.
        WHEN profiles.get_cloud_selection() runs.
        THEN profiles.get_cloud_selection().chunk_chars equals 1200 and
          Reader().get_active_profile().chunk_chars equals 1200.
        """
        from app.dataservices.embedding_profile_service import EmbeddingProfileService as Reader
        profiles = EmbeddingProfileService(self.store.database_url)
        cloud = SimpleNamespace(model_id=str(uuid4()), model_name='unknown', bifrost_params={'model': 'provider/unknown'})
        prepared = SimpleNamespace(policy=SimpleNamespace(model='provider/unknown', tokenizer='unicode-characters', max_tokens=1200))
        with patch('shared.cloud_embedding_policy.cloud_preparation', return_value=prepared):
            profiles.set_cloud_selection(cloud, 384, 32, 1200)
        self.assertEqual(profiles.get_cloud_selection().chunk_chars, 1200)
        with patch('app.dataservices.embedding_profile_service.settings', SimpleNamespace(database_url=self.store.database_url)):
            self.assertEqual(Reader().get_active_profile().chunk_chars, 1200)

    def test_chunk_token_target_round_trips_for_both_routes(self):
        """
        GIVEN the model source store case configured with profiles and cloud.
        WHEN profiles.get_cloud_selection() runs.
        THEN profiles.get_cloud_selection().chunk_target_tokens equals 800 and
          Reader().get_active_profile().chunk_target_tokens equals 800.
        """
        from app.dataservices.embedding_profile_service import EmbeddingProfileService as Reader
        profiles = EmbeddingProfileService(self.store.database_url)
        cloud = SimpleNamespace(model_id=str(uuid4()), model_name='embedding', bifrost_params={'model':'openai/text-embedding-3-small'})
        with patch('app.dataservices.embedding_profile_service.settings', SimpleNamespace(database_url=self.store.database_url)):
            profiles.set_cloud_selection(cloud, 1536, chunk_target_tokens=800)
            self.assertEqual(profiles.get_cloud_selection().chunk_target_tokens, 800)
            self.assertEqual(Reader().get_active_profile().chunk_target_tokens, 800)
            profiles.set_local_selection('local-model', 384, chunk_target_tokens=200)
            self.assertEqual(profiles.get_local_selection().chunk_target_tokens, 200)
            self.assertEqual(Reader().get_active_profile().chunk_target_tokens, 200)
            profiles.set_active_route('cloud_bifrost')
            self.assertEqual(Reader().get_active_profile().chunk_target_tokens, 800)

    def test_clear_active_cloud_does_not_choose_fallback_or_clear_new_selection(self):
        """
        GIVEN the model source store case configured with profiles and cloud.
        WHEN profiles.set_cloud_selection() runs.
        THEN clear active cloud does not choose fallback or clear new selection.
        """
        profiles = EmbeddingProfileService(self.store.database_url)
        profiles.set_local_selection('local-model', 384)
        cloud = SimpleNamespace(model_id=str(uuid4()), model_name='embedding', bifrost_params={'model':'openai/text-embedding-3-small'})
        profiles.set_cloud_selection(cloud, 1536)
        with self.assertRaises(EmbeddingProfileError):
            profiles.clear_cloud_selection(str(uuid4()))
        self.assertEqual(profiles.get_cloud_selection().model_id, cloud.model_id)
        profiles.clear_cloud_selection(cloud.model_id)
        self.assertIsNone(profiles.get_active_route())
        self.assertIsNotNone(profiles.get_local_selection())

    def test_source_crud_and_referenced_delete(self):
        """
        GIVEN the model source store case configured with model.
        WHEN self.store.delete() runs.
        THEN self.store.source(self.source.id).endpoint equals self.source.endpoint and
          ModelSourceError is raised.
        """
        self.source.endpoint = 'http://llm:9000/v1'
        self.store.save(self.source)
        self.assertEqual(self.store.source(self.source.id).endpoint, self.source.endpoint)
        model = BifrostModelInput('fixture', self.source.id, 'model')
        self.store.save_deployment(str(uuid4()), model)
        with self.assertRaises(ModelSourceError):
            self.store.delete(self.source.id)

    def test_provider_cannot_change_in_place(self):
        """
        GIVEN the model source store fixtures used by this case.
        WHEN str() runs.
        THEN provider cannot change in place.
        """
        self.source.provider = 'openai'; self.source.credential_id = str(uuid4())
        with self.assertRaises(ModelSourceError):
            self.store.save(self.source)
        self.assertEqual(self.store.source(self.source.id).provider, 'local')

    def test_failed_application_is_retryable_and_key_free(self):
        """
        GIVEN the model source store fixtures used by this case.
        WHEN str() runs.
        THEN failed application is retryable and key free.
        """
        class Service(BifrostModelService):
            failed = True
            payloads = []

            def _request(self, method, path, payload=None):
                if path == '/v2/model/info': return {'data': []}
                self.payloads.append(payload)
                if self.failed: raise BifrostModelError('fixture failure')
                return {}

        # Inject the isolated registry without requiring a deployment environment.
        service = Service.__new__(Service); service.store = self.store
        model_id = str(uuid4())
        with self.assertRaises(BifrostModelError):
            service.update_model(model_id, BifrostModelInput('fixture', self.source.id, 'model'))
        self.assertEqual(self.store.deployment(model_id)['sync_state'], 'failed')
        service.failed = False; service.synchronize(model_id)
        self.assertEqual(self.store.deployment(model_id)['sync_state'], 'applied')
        self.assertEqual(service.payloads[0], {})

    def test_no_key_columns(self):
        """
        GIVEN the model source store fixtures used by this case.
        WHEN self.store.query() runs.
        THEN 'api_key' is absent from [row['column_name'] for row in columns].
        """
        columns = self.store.query("SELECT column_name FROM information_schema.columns WHERE table_schema='ai' AND table_name IN ('model_sources','model_deployments')")
        self.assertNotIn('api_key', [row['column_name'] for row in columns])

    def test_local_provider_name_is_required_and_unique_in_database(self):
        """
        GIVEN the model source store fixtures used by this case.
        WHEN self.store.source() runs.
        THEN local provider name is required and unique in database.
        """
        with self.assertRaisesRegex(ModelSourceError, 'unique local provider name'):
            self.store.save(ModelSource(str(uuid4()), 'local', 'http://other:8000'))
        with self.assertRaisesRegex(ModelSourceError, 'already exists'):
            self.store.save(ModelSource(str(uuid4()), 'local', 'http://other:8000',
                                        local_name=self.source.local_name.upper()))
        self.source.local_name = 'Renamed server'
        self.store.save(self.source)
        self.assertEqual(self.store.source(self.source.id).local_name, 'Renamed server')

    def test_used_provider_removal_reports_count_and_retains_models(self):
        """
        GIVEN the model source store case configured with model ID.
        WHEN self.store.delete() runs.
        THEN used provider removal reports count and retains models.
        """
        model_id = str(uuid4())
        self.store.save_deployment(model_id, BifrostModelInput('test-model', self.source.id, 'model'))
        self.assertEqual(self.store.usage_counts()[self.source.id], 1)
        with self.assertRaisesRegex(ModelSourceError, 'in use by 1 model'):
            self.store.delete(self.source.id)
        self.assertEqual(str(self.store.deployment(model_id)['source_id']), self.source.id)
        self.store.query('DELETE FROM ai.model_deployments WHERE id=%s', (model_id,), fetch=False)
        self.store.delete(self.source.id)
        with self.assertRaisesRegex(ModelSourceError, 'does not exist'):
            self.store.source(self.source.id)

    def test_stale_synchronization_cannot_report_new_edit_applied(self):
        """
        GIVEN the model source store case configured with model ID and model.
        WHEN self.store.save_deployment() runs.
        THEN stale synchronization cannot report new edit applied.
        """
        model_id = str(uuid4())
        model = BifrostModelInput('fixture', self.source.id, 'model')
        self.store.save_deployment(model_id, model)
        revision = self.store.deployment(model_id)['revision']
        model.provider_model_name = 'new-model'
        self.store.save_deployment(model_id, model)
        with self.assertRaises(ModelSourceError):
            self.store.mark(model_id, 'applied', revision)
        self.assertEqual(self.store.deployment(model_id)['sync_state'], 'pending')


if __name__ == '__main__': unittest.main()
