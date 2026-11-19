# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import json
import importlib.util
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from shared.embedding_policy import EmbeddingPolicy, EmbeddingPolicyError, EmbeddingInputTooLong, PreparedModel, effective_limit
from shared.embedding_space import embedding_space


class CharacterTokenizer:
    def count(self, text):
        return len(text) + 2  # Include CLS/SEP overhead.

    def offsets(self, text):
        return [(i, i + 1) for i in range(len(text))]


def prepared_model(**changes):
    policy = EmbeddingPolicy('fixture', 'revision', 'tokenizer', 32, 'query: ', '', ('fixture',), 'fixture')
    return PreparedModel(replace(policy, **changes), CharacterTokenizer())


class PreparationTests(unittest.TestCase):
    def test_cohere_light_exact_limit_and_no_silent_truncation(self):
        """
        GIVEN the embedding preparation case configured with model and text.
        WHEN model.token_count() runs.
        THEN model.token_count() equals 508 and model.inputs() equals [text].
        """
        from shared.cloud_embedding_policy import cloud_preparation
        model = cloud_preparation('cohere/embed-english-light-v3.0')
        text = 'hello ' * 508
        self.assertEqual(model.token_count(text), 508)
        for query in (False, True):
            self.assertEqual(model.inputs([text], query=query), [text])
            with self.assertRaises(EmbeddingInputTooLong):
                model.inputs(['hello ' * 509], query=query)
        chunks = list(model.split('hello ' * 509))
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertLessEqual(len(model.tokenizer.tokenizer.encode(chunk, add_special_tokens=False).ids), 508)
        self.assertEqual(cloud_preparation('openai/embed-english-light-v3.0').policy.backend, 'unverified-cloud')

    def test_cohere_light_splitting_preserves_text_and_unicode(self):
        """
        GIVEN the embedding preparation case configured with model.
        WHEN range() runs.
        THEN cohere light splitting preserves text and unicode.
        """
        from shared.cloud_embedding_policy import cloud_preparation
        model = cloud_preparation('cohere/embed-english-light-v3.0')
        text = ''.join(f'Paragraph {i}: A résumé includes experience. 日本語 😀 is preserved.\n\n' for i in range(180))
        chunks = list(model.split(text))
        self.assertGreater(len(chunks), 1)
        self.assert_coverage(text, chunks)
        self.assertTrue(all(model.token_count(chunk) <= 508 for chunk in chunks))
        self.assertEqual(model.inputs(['Where is it?'], query=True), ['Where is it?'])

    def test_cohere_light_can_be_selected_with_fixed_dimensions(self):
        """
        GIVEN embedding preparation with fixed dimensions.
        WHEN service.set_cloud_selection() runs.
        THEN selection.vector_dimensions equals 384.
        """
        from types import SimpleNamespace
        from console.services.embedding_profile_service import EmbeddingProfileService, EmbeddingProfileError
        model = SimpleNamespace(model_id='fixture', model_name='Cohere Light', provider='cohere',
            provider_model_name='embed-english-light-v3.0', litellm_params={'model': 'cohere/embed-english-light-v3.0'})
        service = EmbeddingProfileService(database_url='postgresql://unused')
        with patch.object(service, '_stage_change', return_value=True):
            selection = service.set_cloud_selection(model, 384)
            self.assertEqual(selection.vector_dimensions, 384)
            with self.assertRaisesRegex(EmbeddingProfileError, '384'):
                service.set_cloud_selection(model, 1536)

    def assert_coverage(self, text, chunks):
        covered, last = 0, 0
        for chunk in chunks:
            start = text.find(chunk, last)
            self.assertGreaterEqual(start, 0)
            self.assertLessEqual(start, covered)
            covered = start + len(chunk)
            last = start + 1
        self.assertEqual(covered, len(text))

    def test_boundaries_overlap_unicode_and_full_source_coverage(self):
        """
        GIVEN the embedding preparation case configured with model.
        WHEN chr() runs.
        THEN len() is greater than 2 and all() is true.
        """
        model = prepared_model(document_prefix='passage: ')
        text = 'First paragraph is useful.\n\nSecond paragraph: résumé 日本語 😀. ' + ''.join(chr(0x400 + n) for n in range(100))
        chunks = list(model.split(text))
        self.assertGreater(len(chunks), 2)
        self.assert_coverage(text, chunks)
        self.assertTrue(all(model.token_count(c) <= 32 for c in chunks))
        self.assertTrue(any(chunks[i][-2:] in chunks[i+1] for i in range(len(chunks)-1)))

    def test_exact_limit_special_tokens_and_instruction_overhead(self):
        """
        GIVEN the embedding preparation fixtures used by this case.
        WHEN prepared_model() runs.
        THEN list() equals ['x' * 30] and model.inputs() equals ['query: ' + 'x' * 23].
        """
        model = prepared_model()
        self.assertEqual(list(model.split('x' * 30)), ['x' * 30])
        self.assertEqual(model.inputs(['x' * 23], query=True), ['query: ' + 'x' * 23])
        with self.assertRaisesRegex(EmbeddingInputTooLong, 'Shorten'):
            model.inputs(['x' * 24], query=True)
        with self.assertRaisesRegex(EmbeddingInputTooLong, 'Prepare'):
            model.inputs(['x' * 31])

    def test_preparation_id_excludes_query_but_includes_document_rules(self):
        """
        GIVEN the embedding preparation case configured with policy.
        WHEN replace() runs.
        THEN preparation ID excludes query but includes document rules.
        """
        policy = prepared_model().policy
        self.assertEqual(policy.preparation_id, replace(policy, query_prefix='new query: ').preparation_id)
        self.assertNotEqual(policy.preparation_id, replace(policy, document_prefix='passage: ').preparation_id)
        self.assertNotEqual(policy.preparation_id, replace(policy, max_tokens=64).preparation_id)
        profile = dict(model_reference='arctic', vector_dimensions=1024)
        self.assertEqual(embedding_space(profile), embedding_space({**profile, 'document_format': ''}))
        self.assertNotEqual(embedding_space(profile), embedding_space({**profile, 'document_format': 'changed'}))
        self.assertNotEqual(embedding_space({**profile, 'provider_model':'text-embedding-3-large'}),
                            embedding_space({**profile, 'provider_model':'text-embedding-3-small'}))

    def test_limits_ignore_unspecified_sentinel_and_choose_supported_ceiling(self):
        """
        GIVEN the embedding preparation fixtures used by this case.
        WHEN effective_limit() runs.
        THEN limits ignore unspecified sentinel and choose supported ceiling.
        """
        self.assertEqual(effective_limit(10**30, 512, 256), 256)
        with self.assertRaises(EmbeddingPolicyError):
            effective_limit(None, 10**30)

    def test_openai_roundtrip_and_unknown_model(self):
        """
        GIVEN the embedding preparation fixtures used by this case.
        WHEN cloud_preparation() runs.
        THEN len() is greater than 1 and all() is true.
        """
        from shared.cloud_embedding_policy import cloud_preparation
        model = cloud_preparation('openai/text-embedding-3-large')
        text = 'é😀日本語 ' * 3000
        chunks = list(model.split(text))
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(model.token_count(c) <= model.policy.max_tokens for c in chunks))
        self.assertEqual(model.inputs(['question'], query=True), ['question'])
        self.assertTrue(all(c in text for c in chunks))
        self.assertEqual(cloud_preparation('unresolved/unknown').policy.backend, 'unverified-cloud')

    def test_prepared_chunks_are_not_stripped_after_tokenization(self):
        """
        GIVEN the embedding preparation fixtures used by this case.
        WHEN embedding_batches() runs.
        THEN prepared chunks are not stripped after tokenization.
        """
        from app.services.file_runner import embedding_batches
        self.assertEqual(list(embedding_batches([' trailing ', ' leading'], 8, 3, 1000, clean=False)),
                         [[' trailing ', ' leading']])

    def test_local_request_checks_revision_and_retries_without_losing_text(self):
        """
        GIVEN the embedding preparation case configured with profile.
        WHEN prepare_chunks() runs.
        THEN local request checks revision and retries without losing text.
        """
        from app.services.embedding_preparation import prepare_chunks
        profile = {'route_type': 'local_fastembed', 'model_reference': 'test',
                   'preparation': {'preparation_id': 'v1'}}
        response = {'preparation_id': 'v1', 'chunks': [{'text': 'one '}, {'text': ' two'}]}
        with patch('app.services.embedding_preparation.local_request', return_value=response) as request:
            self.assertEqual(list(prepare_chunks(['source'], profile, Mock(), lambda f:f())), ['one ', ' two'])
            self.assertEqual(request.call_args.args[1]['preparation_id'], 'v1')
        with patch('app.services.embedding_preparation.local_request', return_value={**response, 'preparation_id': 'v2'}):
            with self.assertRaises(EmbeddingPolicyError):
                list(prepare_chunks(['source'], profile, Mock(), lambda f:f()))

    def test_transport_windows_preserve_coverage_and_overlap(self):
        """
        GIVEN the embedding preparation case configured with model and profile.
        WHEN prepare_chunks() runs.
        THEN chunk appears in text and model.token_count() is at most 4096.
        """
        from app.services.embedding_preparation import prepare_chunks
        model = prepared_model(max_tokens=4096)
        profile = {'route_type':'local_fastembed', 'model_reference':'test', 'preparation':{'preparation_id':'v1'}}
        text = ''.join(chr(0x400 + n % 400) for n in range(70000))
        def prepare(path, body):
            return {'preparation_id':'v1', 'chunks':[{'text':c} for c in model.split(body['texts'][0])]}
        with patch('app.services.embedding_preparation.local_request', side_effect=prepare):
            chunks = list(prepare_chunks([text], profile, Mock(), lambda f:f()))
        # Recover positions despite the intentionally repeating fixture.
        covered = 0
        for chunk in chunks:
            self.assertIn(chunk, text)
            self.assertLessEqual(model.token_count(chunk),4096)
            start = text.rfind(chunk, max(0, covered - 4096), covered + len(chunk))
            self.assertGreaterEqual(start, 0)
            covered = start + len(chunk)
        self.assertEqual(covered,len(text))

    def test_cloud_activation_uses_reference_default_for_unknown_model(self):
        """
        GIVEN the embedding preparation case configured with model.
        WHEN set_cloud_selection() runs.
        THEN cloud activation uses reference default for unknown model.
        """
        from types import SimpleNamespace
        from console.services.embedding_profile_service import EmbeddingProfileService, EmbeddingProfileError
        model = SimpleNamespace(model_id='unknown-id', model_name='Unknown', litellm_params={'model':'unknown/model'})
        with patch.object(EmbeddingProfileService, '_stage_change', return_value=True):
            selection = EmbeddingProfileService('unused').set_cloud_selection(model, 1024)
        self.assertIsNone(selection.chunk_chars)

    def test_search_reports_overlong_query_without_marking_dependency_unavailable(self):
        """
        GIVEN the embedding preparation fixtures used by this case.
        WHEN search() runs.
        THEN search reports overlong query without marking dependency unavailable.
        """
        from app.api.routes.search import search
        from app.schemas.search import SearchRequest
        from fastapi import HTTPException
        with patch('app.api.routes.search.native_identity', return_value=(Mock(),'test')), \
             patch('app.api.routes.search.SearchService') as service:
            service.return_value.search_authorized.side_effect = EmbeddingInputTooLong('Shorten the search query.')
            with self.assertRaises(HTTPException) as raised:
                search(SearchRequest(query='question'), 'Bearer test', 'openai')
            self.assertEqual(raised.exception.status_code,422)

    def test_policy_generation_identity_changes_with_dimensions(self):
        """
        GIVEN embedding preparation with dimensions.
        WHEN resolve_preparation() runs.
        THEN first['generation_preparation_id'] differs from
          second['generation_preparation_id'].
        """
        from app.services.embedding_preparation import resolve_preparation
        profile = {'route_type':'local_fastembed', 'model_reference':'test', 'vector_dimensions':3}
        with patch('app.services.embedding_preparation.local_request', return_value=prepared_model().policy.public()):
            first = resolve_preparation(profile)
            second = resolve_preparation({**profile,'vector_dimensions':4})
        self.assertNotEqual(first['generation_preparation_id'],second['generation_preparation_id'])


@unittest.skipUnless(importlib.util.find_spec('fastembed'), 'FastEmbed service extra required')
class LocalMetadataTests(unittest.TestCase):
    def fixture(self, directory, name='snowflake/snowflake-arctic-embed-l'):
        from tokenizers import Tokenizer, models, pre_tokenizers, processors
        from fastembed.text.onnx_embedding import OnnxTextEmbedding
        tokenizer = Tokenizer(models.WordLevel({'[UNK]':0, '[CLS]':1, '[SEP]':2, 'a':3}, unk_token='[UNK]'))
        tokenizer.pre_tokenizer = pre_tokenizers.Whitespace()
        tokenizer.post_processor = processors.TemplateProcessing(single='[CLS] $A [SEP]', special_tokens=[('[CLS]',1),('[SEP]',2)])
        root = Path(directory)
        tokenizer.save(str(root / 'tokenizer.json'))
        (root / 'tokenizer_config.json').write_text(json.dumps({'model_max_length':512}))
        backend = object.__new__(OnnxTextEmbedding)
        backend._model_dir = root
        return backend

    def test_publisher_prompts_and_cached_offline_resolution(self):
        """
        GIVEN the embedding preparation fixtures used by this case.
        WHEN first.inputs() runs.
        THEN publisher prompts and cached offline resolution.
        """
        from fastembed_service.preparation import resolve, QUERY
        with tempfile.TemporaryDirectory() as directory:
            backend = self.fixture(directory)
            Path(directory, 'config_sentence_transformers.json').write_text(json.dumps({'prompts':{'query':QUERY}}))
            Path(directory, 'sentence_bert_config.json').write_text(json.dumps({'max_seq_length':256}))
            first = resolve('snowflake/snowflake-arctic-embed-l', backend, directory)
            self.assertEqual(first.inputs(['question'], query=True), [QUERY + 'question'])
            self.assertEqual(first.inputs(['document']), ['document'])
            self.assertEqual(first.policy.max_tokens, 256)
            with patch('huggingface_hub.HfApi', side_effect=AssertionError('network forbidden')):
                second = resolve('snowflake/snowflake-arctic-embed-l', backend, directory, fetch_metadata=True)
            self.assertEqual(first.policy, second.policy)

    def test_missing_and_conflicting_instructions_are_rejected(self):
        """
        GIVEN the embedding preparation fixtures used by this case.
        WHEN self.fixture() runs.
        THEN missing and conflicting instructions are rejected.
        """
        from fastembed_service.preparation import resolve
        with tempfile.TemporaryDirectory() as directory:
            backend = self.fixture(directory)
            with self.assertRaisesRegex(EmbeddingPolicyError, 'unresolved'):
                resolve('unknown/model', backend, directory)
            Path(directory, 'config_sentence_transformers.json').write_text(json.dumps({'prompts':{'query':'wrong'}}))
            with self.assertRaisesRegex(EmbeddingPolicyError, 'conflict'):
                resolve('snowflake/snowflake-arctic-embed-l', backend, directory)

    def test_fastembed_receives_prompt_exactly_once_and_invalid_input_does_not_reload(self):
        """
        GIVEN the embedding preparation fixtures used by this case.
        WHEN manager.embed() runs.
        THEN FastEmbed receives prompt exactly once and invalid input does not reload.
        """
        from fastembed_service.model_manager import ModelManager, ModelManagerError
        from fastembed_service.preparation import QUERY
        with tempfile.TemporaryDirectory() as directory, patch('fastembed_service.model_manager.use_cuda', return_value=False):
            manager = ModelManager(directory)
            manager.get_model = Mock(return_value=Mock(downloaded=True, dimensions=3))
            prepared = prepared_model(max_tokens=256, query_prefix=QUERY)
            loaded = Mock()
            loaded.embed.return_value = [[1.,0.,0.]]
            with patch.object(manager, 'preparation', return_value=prepared), patch.object(manager, '_load_model', return_value=loaded) as load:
                manager.embed('test', ['question'], 3, query=True)
                loaded.embed.assert_called_once_with([QUERY + 'question'])
                loaded.query_embed.assert_not_called()
                load.reset_mock()
                with self.assertRaises(ModelManagerError):
                    manager.embed('test', ['x' * 300], 3, query=True)
                load.assert_not_called()


if __name__ == '__main__':
    unittest.main()
