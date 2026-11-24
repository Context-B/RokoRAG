# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import unittest
from unittest.mock import MagicMock, patch

from app.models.entities import EmbeddingProfile
from console.main import embedding_config_response
from console.services.embedding_profile_service import CloudEmbeddingSelection, LocalEmbeddingSelection


class EmbeddingDefaultsTests(unittest.TestCase):
    def test_profile_defaults_and_explicit_overrides(self):
        """
        GIVEN the embedding defaults fixtures used by this case.
        WHEN the test evaluates the prepared state.
        THEN profile defaults and explicit overrides.
        """
        for route, expected in [('local_fastembed', 8), ('cloud_bifrost', 64)]:
            with self.subTest(route=route):
                self.assertEqual(EmbeddingProfile(None, 'test', route, 384).embedding_batch_size, expected)
                self.assertEqual(EmbeddingProfile(None, 'test', route, 384, 32).embedding_batch_size, 32)
        self.assertEqual(LocalEmbeddingSelection('local', 384).embedding_batch_size, 8)
        self.assertEqual(CloudEmbeddingSelection('id', 'cloud', 384).embedding_batch_size, 64)

    def test_display_uses_selected_routes_saved_value_or_default(self):
        """
        GIVEN the embedding defaults fixtures used by this case.
        WHEN embedding_config_response() runs.
        THEN display uses selected routes saved value or default.
        """
        for route, expected_default in [('local_fastembed', 8), ('cloud_bifrost', 64)]:
            for custom in [None, 32]:
                with self.subTest(route=route, custom=custom):
                    profiles = MagicMock()
                    profiles.get_active_route.return_value = 'local_fastembed'
                    profiles.get_local_selection.return_value = LocalEmbeddingSelection('local', 384, custom) if custom else None
                    profiles.get_cloud_selection.return_value = CloudEmbeddingSelection('id', 'cloud', 384, custom) if custom else None
                    with (
                        patch('console.main.index_lifecycle_context', return_value={}),
                        patch('console.main.embedding_models', return_value=[]),
                        patch('console.main.embedding_profile_service', return_value=profiles),
                        patch('console.main.fastembed_model_service') as local,
                        patch('console.main.templates.TemplateResponse') as render,
                        patch('console.main.EmbeddingRebuildService') as rebuild,
                    ):
                        local.return_value.list_models.return_value = []
                        embedding_config_response(MagicMock(), displayed_route=route)
                    context = render.call_args.kwargs['context']
                    self.assertEqual(context['embedding_batch_size'], custom or expected_default)
                    self.assertEqual(context['local_batch_default'], 8)
                    self.assertEqual(context['cloud_batch_default'], 64)
