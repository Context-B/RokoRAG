# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import unittest
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from jinja2 import Environment, FileSystemLoader

from shared.audit_context import AuditContext
from tests.console_auth_fixtures import administrator_principal, confirmed_native_audit

from console.main import (
    apply_embedding_config,
    clear_cloud_embedding_selection,
    embedding_config_response,
    embedding_models,
    embedding_selection_changed,
)
from console.services.fastembed_model_service import FastEmbedModelError, FastEmbedModelService


class _FormRequest:
    def __init__(self, values: dict[str, str]) -> None:
        self.values = values
        self.state = SimpleNamespace(audit_context=AuditContext.from_principal(administrator_principal()))

    async def form(self) -> dict[str, str]:
        return self.values


class AiConfigurationTemplateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        template_root = Path(__file__).parents[1] / "console" / "templates"
        cls.environment = Environment(loader=FileSystemLoader(template_root))
        from console.main import templates
        cls.environment.globals.update(templates.env.globals)
        from console.model_sources import templates as source_templates
        cls.environment.globals.update(source_templates.env.globals)
        cls.environment.globals['automatic_chunking'] = {}
        cls.environment.globals['parsing_resources'] = SimpleNamespace(
            gpu_uuid=None, replicas=2, workers=1, capacity=2)

    def test_tabs_load_only_their_own_controls(self) -> None:
        """
        GIVEN the ai configuration templates case configured with sections.
        WHEN render() runs.
        THEN f'href="/admin/ai?tab={tab}" aria-current="page"' appears in rendered and
          f'id="{section}"' in rendered equals section in expected.
        """
        sections = {
            'parsing': [],
            'embeddings': ['embedding-config'],
            'models': ['model-list', 'fastembed-model-list'],
            'providers': ['model-sources'],
        }
        for tab, expected in sections.items():
            with self.subTest(tab=tab):
                rendered = self.environment.get_template('admin/ai_config.html').render(active_tab=tab)
                self.assertIn(f'href="/admin/ai?tab={tab}" aria-current="page"', rendered)
                for section in ['embedding-config', 'model-list', 'fastembed-model-list', 'model-sources']:
                    self.assertEqual(f'id="{section}"' in rendered, section in expected)
                self.assertIn('id="model-editor"', rendered)
                self.assertIn('id="fastembed-model-editor"', rendered)

    def test_managed_parsing_is_not_presented_as_configured(self) -> None:
        """
        GIVEN the ai configuration templates fixtures used by this case.
        WHEN render() runs.
        THEN managed parsing is not presented as configured.
        """
        rendered = self.environment.get_template('admin/ai_config.html').render(active_tab='parsing')
        self.assertIn('Local Docling', rendered)
        self.assertIn('Managed Docling (cloud)', rendered)
        self.assertIn('Not yet available in RokoRAG', rendered)
        self.assertNotIn('name="api_key"', rendered)

    def test_tab_order_and_default(self) -> None:
        """
        GIVEN the ai configuration templates fixtures used by this case.
        WHEN render() runs.
        THEN [rendered.index(tab) for tab in tabs] equals sorted() and the expected text
          appears in rendered.
        """
        rendered = self.environment.get_template('admin/ai_config.html').render()
        tabs = ['/admin/ai?tab=' + key for key in ('providers', 'models', 'parsing', 'embeddings')]
        assert [rendered.index(tab) for tab in tabs] == sorted(rendered.index(tab) for tab in tabs)
        self.assertIn('href="/admin/ai?tab=providers" aria-current="page"', rendered)

    def test_connections_have_no_name_input(self) -> None:
        """
        GIVEN the ai configuration templates case configured with source.
        WHEN render() runs.
        THEN 'name="name"' is absent from rendered and 'OpenAI' appears in rendered.
        """
        from shared.model_sources import ModelSource
        source = ModelSource('11111111-1111-1111-1111-111111111111', 'openai', 'https://api.openai.com/v1')
        rendered = self.environment.get_template('admin/partials/model_sources.html').render(
            sources=[source], editing=source)
        self.assertNotIn('name="name"', rendered)
        self.assertIn('OpenAI', rendered)
        self.assertIn('https://api.openai.com/v1', rendered)

    def test_model_input_uses_provider_identifier_without_custom_name(self) -> None:
        """
        GIVEN the ai configuration templates case configured with model.
        WHEN model.validate() runs.
        THEN model input uses provider identifier without custom name.
        """
        from console.main import model_input
        model = model_input({'source_id': 'connection', 'provider_model_name': 'text-embedding-3-large',
                             'model_name': 'ignored custom name', 'is_active': 'on'})
        self.assertEqual(model.model_name, 'text-embedding-3-large')
        self.assertEqual(model.validate(), {})

    def test_catalog_owns_the_general_add_model_action(self) -> None:
        """
        GIVEN the ai configuration templates fixtures used by this case.
        WHEN render() runs.
        THEN 'Bifrost model deployments' appears in rendered and
          'hx-get="/admin/ai/models/new"' appears in rendered.
        """
        rendered = self.environment.get_template(
            "admin/partials/model_list.html"
        ).render(models=[], used_model_ids=set(), error="")

        self.assertIn("Bifrost model deployments", rendered)
        self.assertIn('hx-get="/admin/ai/models/new"', rendered)
        self.assertIn('hx-target="#model-editor"', rendered)
        self.assertIn("future AI processing tasks", rendered)

    def test_model_editor_selects_source_without_collecting_secrets(self) -> None:
        """
        GIVEN the ai configuration templates case configured with model.
        WHEN render() runs.
        THEN model editor selects source without collecting secrets.
        """
        model = SimpleNamespace(
            model_name="",
            provider="openai",
            provider_model_name="",
            api_base="",
            api_version="",
            is_active=True,
        )
        rendered = self.environment.get_template(
            "admin/partials/model_form.html"
        ).render(
            model=model,
            model_id="",
            errors={},
            message="",
            deleted=False,
        )

        self.assertIn('role="dialog"', rendered)
        self.assertIn('aria-modal="true"', rendered)
        self.assertIn("max-w-xl", rendered)
        self.assertIn('name="source_id"', rendered)
        self.assertNotIn('name="api_key"', rendered)
        self.assertNotIn('name="api_base"', rendered)
        self.assertNotIn('name="model_name"', rendered)
        self.assertNotIn('Display name', rendered)
        self.assertIn('aria-label="Close model editor"', rendered)

    def test_cloud_empty_state_opens_the_shared_model_modal(self) -> None:
        """
        GIVEN the ai configuration templates fixtures used by this case.
        WHEN render() runs.
        THEN the expected text appears in rendered and 'Add embedding model' appears in
          rendered.
        """
        rendered = self.environment.get_template(
            "admin/partials/embedding_config.html"
        ).render(
            models=[],
            selection=None,
            local_selection=None,
            active_route=None,
            displayed_route="cloud_bifrost",
            downloaded_local_models=[],
            available_local_models=[],
            vector_dimensions=1536,
            error="",
            message="",
        )

        self.assertIn("No active Bifrost embedding models are available", rendered)
        self.assertIn("Add embedding model", rendered)
        self.assertIn('hx-target="#model-editor"', rendered)
        self.assertNotIn('value="cloud_bifrost"  disabled', rendered)

    def test_route_selection_reveals_associated_settings_within_one_panel(self) -> None:
        """
        GIVEN the ai configuration templates case configured with model.
        WHEN render() runs.
        THEN 'cloud-embedding-settings' appears in rendered and
          'local-embedding-settings' appears in rendered.
        """
        model = SimpleNamespace(
            model_id="embedding-1",
            model_name="text-embedding-3-small",
            purpose_label="Embeddings",
            output_vector_size=1536,
        )
        rendered = self.environment.get_template(
            "admin/partials/embedding_config.html"
        ).render(
            models=[model],
            selection=None,
            local_selection=None,
            active_route="local_fastembed",
            displayed_route="local_fastembed",
            downloaded_local_models=[],
            available_local_models=[],
            vector_dimensions=1536,
            embedding_batch_size=8,
            local_batch_default=8,
            cloud_batch_default=64,
            error="",
            message="",
        )

        self.assertIn("cloud-embedding-settings", rendered)
        self.assertIn("local-embedding-settings", rendered)
        self.assertIn("classList.toggle('hidden'", rendered)
        self.assertIn("Selection not yet applied", rendered)
        self.assertIn('id="apply-embedding-configuration" type="submit" disabled', rendered)
        self.assertIn("updateEmbeddingApplyState", rendered)
        self.assertIn("!available || !changed", rendered)
        self.assertIn(
            'id="cloud-embedding-settings" data-available="true" class="border-t border-slate-200 p-4 hidden"',
            rendered,
        )
        self.assertIn(
            'id="local-embedding-settings" data-available="false" class="border-t border-slate-200 p-4 "',
            rendered,
        )
        self.assertIn('hx-post="/admin/ai/embedding/apply"', rendered)
        self.assertEqual(rendered.count('href="/admin/ai?tab=models#fastembed-model-list"'), 2)
        self.assertIn('name="embedding_batch_size"', rendered)
        self.assertIn('value="8"', rendered)
        self.assertIn('validateEmbeddingCount(batch, 1, 256, false)', rendered)

    def test_cpu_notice_is_confined_to_local_settings(self) -> None:
        """
        GIVEN the ai configuration templates case configured with template and context.
        WHEN template.render() runs.
        THEN CPU notice is confined to local settings.
        """
        template = self.environment.get_template('admin/partials/embedding_config.html')
        context = dict(models=[], downloaded_local_models=[], error='', message='',
                       active_route='cloud_bifrost', displayed_route='cloud_bifrost')
        cloud_view = template.render(**context, local_device='cpu')
        self.assertIn('id="local-embedding-settings" data-available="false" class="border-t border-slate-200 p-4 hidden"', cloud_view)
        self.assertIn('FastEmbed is running on CPU. Local embedding may be slow', cloud_view)
        local_view = template.render(**{**context, 'displayed_route': 'local_fastembed'}, local_device='cpu')
        self.assertIn('id="local-embedding-settings" data-available="false" class="border-t border-slate-200 p-4 "', local_view)
        self.assertIn('FastEmbed is running on CPU. Local embedding may be slow', local_view)
        for device in ('cuda', None):
            with self.subTest(device=device):
                self.assertNotIn('FastEmbed is running on CPU', template.render(**context, local_device=device))

    def test_local_catalog_precedes_config_and_config_lists_downloads_only(self) -> None:
        """
        GIVEN the ai configuration templates case configured with downloaded and
          available.
        WHEN render() runs.
        THEN local catalog precedes config and config lists downloads only.
        """
        downloaded = SimpleNamespace(
            model_name="BAAI/bge-base-en",
            dimensions=768,
            downloaded=True,
            size_gb=0.42,
            license="mit",
            description="Downloaded model",
        )
        available = SimpleNamespace(
            model_name="BAAI/bge-small-en-v1.5",
            dimensions=384,
            downloaded=False,
            size_gb=0.13,
            license="mit",
            description="Available model",
        )
        rendered = self.environment.get_template(
            "admin/partials/embedding_config.html"
        ).render(
            models=[],
            selection=None,
            local_selection=SimpleNamespace(model_name=downloaded.model_name),
            active_route="local_fastembed",
            displayed_route="local_fastembed",
            local_models=[downloaded, available],
            downloaded_local_models=[downloaded],
            available_local_models=[available],
            vector_dimensions=1536,
            error="",
            message="",
        )

        catalog = self.environment.get_template(
            "admin/partials/fastembed_model_list.html"
        ).render(
            models=[downloaded],
            usage_by_model={downloaded.model_name: ["local embedding profile"]},
            error="",
            message="",
        )
        downloader = self.environment.get_template(
            "admin/partials/fastembed_download_form.html"
        ).render(models=[available], error="", message="", completed=False)
        completed_downloader = self.environment.get_template(
            "admin/partials/fastembed_download_form.html"
        ).render(
            models=[available],
            error="",
            message="Downloaded BAAI/bge-small-en-v1.5.",
            completed=True,
        )

        self.assertIn("BAAI/bge-base-en - 768 dimensions", rendered)
        self.assertEqual(rendered.count('href="/admin/ai?tab=models#fastembed-model-list"'), 1)
        self.assertNotIn("BAAI/bge-small-en-v1.5", rendered)
        self.assertNotIn("Downloaded FastEmbed models", rendered)
        self.assertIn("Local FastEmbed models", catalog)
        self.assertNotIn("BAAI/bge-small-en-v1.5", catalog)
        self.assertIn('hx-get="/admin/ai/fastembed/download"', catalog)
        self.assertIn('hx-post="/admin/ai/fastembed/delete"', catalog)
        self.assertIn('role="dialog"', downloader)
        self.assertIn("BAAI/bge-small-en-v1.5", downloader)
        self.assertIn('hx-post="/admin/ai/fastembed/download"', downloader)
        self.assertIn('role="progressbar"', downloader)
        self.assertIn("This can take several minutes", downloader)
        self.assertIn("Downloaded BAAI/bge-small-en-v1.5", completed_downloader)
        self.assertIn("Close", completed_downloader)
        self.assertNotIn('type="submit"', completed_downloader)

    def test_cloud_route_displays_embedding_model_picker(self) -> None:
        """
        GIVEN the ai configuration templates case configured with model.
        WHEN render() runs.
        THEN the expected text appears in rendered and 'name="cloud_model_id"' appears
          in rendered.
        """
        model = SimpleNamespace(
            model_id="embedding-1",
            model_name="text-embedding-3-small",
            purpose_label="Embeddings",
            output_vector_size=1536,
        )
        rendered = self.environment.get_template(
            "admin/partials/embedding_config.html"
        ).render(
            models=[model],
            selection=None,
            local_selection=None,
            active_route="local_fastembed",
            displayed_route="cloud_bifrost",
            downloaded_local_models=[],
            available_local_models=[],
            vector_dimensions=1536,
            error="",
            message="",
        )

        self.assertIn(
            'id="cloud-embedding-settings" data-available="true" class="border-t border-slate-200 p-4 "',
            rendered,
        )
        self.assertIn('name="cloud_model_id"', rendered)
        self.assertIn("text-embedding-3-small", rendered)
        self.assertIn("Apply configuration", rendered)
        self.assertIn('data-embedding-progress role="status"', rendered)
        self.assertIn('data-embedding-request-error role="alert"', rendered)


class EmbeddingModelFilterTests(unittest.TestCase):
    def setUp(self):
        pending = patch("console.main.EmbeddingRebuildService.latest", return_value=None)
        pending.start()
        self.addCleanup(pending.stop)

    def test_runtime_device_is_optional_to_embedding_configuration(self):
        """
        GIVEN the ai configuration templates case configured with profiles.
        WHEN embedding_config_response() runs.
        THEN runtime device is optional to embedding configuration.
        """
        profiles = MagicMock()
        profiles.get_cloud_selection.return_value = None
        profiles.get_local_selection.return_value = None
        profiles.get_active_route.return_value = 'local_fastembed'
        with (
            patch('console.main.embedding_models', return_value=[]),
            patch('console.main.embedding_profile_service', return_value=profiles),
            patch('console.main.fastembed_model_service') as local,
            patch('console.main.templates.TemplateResponse') as render,
        ):
            local.return_value.list_models.return_value = []
            local.return_value.runtime_device.return_value = 'cpu'
            embedding_config_response(MagicMock())
            self.assertEqual(render.call_args.kwargs['context']['local_device'], 'cpu')
            local.return_value.runtime_device.side_effect = FastEmbedModelError('Health unavailable')
            embedding_config_response(MagicMock())
            self.assertIsNone(render.call_args.kwargs['context']['local_device'])
            self.assertEqual(render.call_args.kwargs['context']['error'], '')

    def test_stale_cloud_selection_remains_clearable_when_local_service_is_down(self):
        """
        GIVEN the ai configuration templates scenario where local service is down.
        WHEN render() runs.
        THEN stale cloud selection remains clearable when local service is down.
        """
        from console.services.fastembed_model_service import FastEmbedModelError
        profiles = MagicMock()
        profiles.get_cloud_selection.return_value = SimpleNamespace(model_id='missing', vector_dimensions=1536)
        profiles.get_local_selection.return_value = None
        profiles.get_active_route.return_value = 'local_fastembed'
        with (
            patch('console.main.embedding_models', return_value=[]),
            patch('console.main.embedding_profile_service', return_value=profiles),
            patch('console.main.fastembed_model_service') as local,
            patch('console.main.templates.TemplateResponse') as render,
        ):
            local.return_value.list_models.side_effect = FastEmbedModelError('Local service unavailable')
            embedding_config_response(MagicMock(), message='Local selection saved.')
        context = render.call_args.kwargs['context']
        self.assertEqual(context['error'], 'Local service unavailable')
        self.assertEqual(context['message'], 'Local selection saved.')
        self.assertIn('saved cloud selection', context['cloud_selection_warning'])
        from console.main import templates

        rendered = templates.env.get_template('admin/partials/embedding_config.html').render(**context)
        self.assertIn('hx-post="/admin/ai/embedding/cloud/clear"', rendered)
        self.assertIn('name="model_id" value="missing"', rendered)

    def test_only_active_embedding_deployments_are_assignable(self) -> None:
        """
        GIVEN the ai configuration templates case configured with active embedding and
          disabled embedding.
        WHEN embedding_models() runs.
        THEN only active embedding deployments are assignable.
        """
        active_embedding = SimpleNamespace(is_active=True, mode="embedding")
        disabled_embedding = SimpleNamespace(is_active=False, mode="embedding")
        vision_model = SimpleNamespace(is_active=True, mode="chat")
        service = MagicMock()
        service.list_models.return_value = [
            active_embedding,
            disabled_embedding,
            vision_model,
        ]

        with patch("console.main.model_service", return_value=service):
            result = embedding_models()

        self.assertEqual(result, [active_embedding])


class ApplyEmbeddingConfigurationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(confirmed_native_audit())
        pending = patch("console.main.EmbeddingRebuildService.latest", return_value=None)
        pending.start()
        self.addCleanup(pending.stop)

    async def test_download_refreshes_catalog_and_picker_on_page(self):
        """
        GIVEN a local embedding model that can be downloaded.
        WHEN the administrator downloads it from the Console.
        THEN the form reports completion and the page receives both catalog and picker
          refresh events.
        """
        from console.main import download_fastembed_model
        service = MagicMock()
        service.download_model.return_value = SimpleNamespace(model_name='downloaded-model')
        with patch('console.main.fastembed_model_service', return_value=service), \
             patch('console.main.fastembed_download_form_response', return_value=MagicMock(headers={})) as render:
            result = await download_fastembed_model(_FormRequest({'model_name': 'downloaded-model'}))
        self.assertTrue(render.call_args.kwargs['completed'])
        events = json.loads(result.headers['HX-Trigger'])
        for name in ('fastembedModelsChanged', 'embeddingModelsChanged'):
            self.assertEqual(events[name]['target'], 'body')

    async def test_clear_cloud_selection_refreshes_model_deletion_controls(self):
        """
        GIVEN a saved cloud model selection whose model is no longer listed.
        WHEN the administrator clears the selection.
        THEN the response confirms the clear and refreshes the model controls.
        """
        with (
            patch('console.main.embedding_profile_service') as profiles,
            patch('console.main.embedding_config_response', return_value=MagicMock(headers={})) as render,
        ):
            response = await clear_cloud_embedding_selection(_FormRequest({'model_id': 'missing'}))
        profiles.return_value.clear_cloud_selection.assert_called_once_with('missing')
        self.assertEqual(response.headers['HX-Trigger'], 'modelsChanged')
        self.assertIn('Cloud selection cleared', render.call_args.kwargs['message'])

    async def test_clear_rejects_missing_selection(self):
        """
        GIVEN a clear-selection form with no model ID.
        WHEN the administrator submits it.
        THEN the form asks for a saved configuration and no selection is cleared.
        """
        with (
            patch('console.main.embedding_profile_service') as profiles,
            patch('console.main.embedding_config_response') as render,
        ):
            await clear_cloud_embedding_selection(_FormRequest({}))
        profiles.return_value.clear_cloud_selection.assert_not_called()
        self.assertIn('Select a saved cloud configuration', render.call_args.kwargs['error'])

    def test_switching_embedding_source_always_counts_as_a_change(self) -> None:
        """
        GIVEN an active local embedding source.
        WHEN the administrator chooses the cloud source with the same displayed model
          name.
        THEN the source change is detected without comparing saved models.
        """
        profiles = MagicMock()
        profiles.get_active_route.return_value = "local_fastembed"

        changed = embedding_selection_changed(
            profiles,
            route_type="cloud_bifrost",
            model_reference="same-displayed-model-name",
            vector_dimensions=768,
        )

        self.assertTrue(changed)
        profiles.get_cloud_selection.assert_not_called()
        profiles.get_local_selection.assert_not_called()

    async def test_cloud_source_and_model_are_applied_together(self) -> None:
        """
        GIVEN an active cloud model that supports embeddings.
        WHEN an administrator applies the cloud source and selects that model.
        THEN the model selection is saved and the response displays the active cloud
          route.
        """
        model = SimpleNamespace(
            model_id="cloud-model-1",
            model_name="text-embedding-3-small",
            is_active=True,
            mode="embedding",
            bifrost_params={"model": "openai/text-embedding-3-small"},
        )
        selection = SimpleNamespace(
            model_id=model.model_id,
            model_name=model.model_name,
            vector_dimensions=1536,
            chunk_chars=None, chunk_target_tokens=400,
        )
        models = MagicMock()
        models.get_model.return_value = model
        profiles = MagicMock()
        profiles.set_cloud_selection.return_value = selection
        profiles.get_active_route.return_value = "cloud_bifrost"
        profiles.get_cloud_selection.return_value = selection

        with (
            patch("console.main.model_service", return_value=models),
            patch("console.main.embedding_profile_service", return_value=profiles),
            patch("console.main.embedding_config_response", return_value="rendered") as response,
        ):
            result = await apply_embedding_config(
                _FormRequest(
                    {
                        "route_type": "cloud_bifrost",
                        "cloud_model_id": model.model_id,
                        "cloud_vector_dimensions": "1536",
                    }
                )
            )

        self.assertEqual(result, "rendered")
        profiles.set_cloud_selection.assert_called_once_with(model, 1536, 64, None, 400)
        self.assertEqual(response.call_args.kwargs["displayed_route"], "cloud_bifrost")
        self.assertIn("now active", response.call_args.kwargs["message"])

    async def test_local_source_and_model_are_applied_together(self) -> None:
        """
        GIVEN a downloaded local embedding model.
        WHEN an administrator applies the local source and selects that model.
        THEN the model selection is saved and the response displays the active local
          route.
        """
        model = SimpleNamespace(
            model_name="BAAI/bge-base-en",
            dimensions=768,
            downloaded=True,
        )
        local_models = MagicMock()
        local_models.get_model.return_value = model
        profiles = MagicMock()
        profiles.set_local_selection.return_value = SimpleNamespace(
            model_name=model.model_name,
            vector_dimensions=model.dimensions,
            chunk_target_tokens=400,
        )
        profiles.get_active_route.return_value = "local_fastembed"
        profiles.get_local_selection.return_value = SimpleNamespace(
            model_name=model.model_name,
            vector_dimensions=model.dimensions,
            chunk_target_tokens=400,
        )

        with (
            patch("console.main.fastembed_model_service", return_value=local_models),
            patch("console.main.embedding_profile_service", return_value=profiles),
            patch("console.main.embedding_config_response", return_value="rendered") as response,
        ):
            result = await apply_embedding_config(
                _FormRequest(
                    {
                        "route_type": "local_fastembed",
                        "local_model_name": model.model_name,
                        "embedding_batch_size": "32",
                    }
                )
            )

        self.assertEqual(result, "rendered")
        profiles.set_local_selection.assert_called_once_with(model.model_name, 768, 32, 400)
        self.assertEqual(response.call_args.kwargs["displayed_route"], "local_fastembed")
        self.assertIn("now active", response.call_args.kwargs["message"])

    async def test_undownloaded_local_model_is_downloaded_then_applied(self) -> None:
        """
        GIVEN a local model in the catalog that has yet to be downloaded.
        WHEN an administrator applies that model.
        THEN the model is downloaded and activated and the response refreshes the local
          catalog.
        """
        requested = SimpleNamespace(
            model_name="BAAI/bge-small-en-v1.5",
            dimensions=384,
            downloaded=False,
        )
        downloaded = SimpleNamespace(
            model_name=requested.model_name,
            dimensions=requested.dimensions,
            downloaded=True,
        )
        local_models = MagicMock()
        local_models.get_model.return_value = requested
        local_models.download_model.return_value = downloaded
        profiles = MagicMock()
        profiles.set_local_selection.return_value = SimpleNamespace(
            model_name=downloaded.model_name,
            vector_dimensions=downloaded.dimensions,
            chunk_target_tokens=400,
        )
        profiles.get_active_route.return_value = "local_fastembed"
        profiles.get_local_selection.return_value = SimpleNamespace(
            model_name=requested.model_name,
            vector_dimensions=requested.dimensions,
            chunk_target_tokens=400,
        )

        with (
            patch("console.main.fastembed_model_service", return_value=local_models),
            patch("console.main.embedding_profile_service", return_value=profiles),
            patch(
                "console.main.embedding_config_response",
                return_value=MagicMock(headers={}),
            ) as response,
        ):
            result = await apply_embedding_config(
                _FormRequest(
                    {
                        "route_type": "local_fastembed",
                        "local_model_name": requested.model_name,
                    }
                )
            )

        self.assertEqual(result.headers["HX-Trigger"], "fastembedModelsChanged")
        local_models.download_model.assert_called_once_with(requested.model_name)
        profiles.set_local_selection.assert_called_once_with(downloaded.model_name, 384, 8, 400)
        self.assertIn("Downloaded", response.call_args.kwargs["message"])
        self.assertIn("now active", response.call_args.kwargs["message"])

    async def test_model_change_with_indexed_documents_requires_confirmation(self) -> None:
        """
        GIVEN an existing indexed corpus and a replacement cloud embedding model.
        WHEN an administrator submits the change.
        THEN the response identifies the pending model and affected document count
          without saving the selection.
        """
        current = SimpleNamespace(
            model_id="cloud-model-1",
            model_name="old-embedding-model",
            vector_dimensions=1536,
            chunk_chars=None, chunk_target_tokens=400,
        )
        replacement = SimpleNamespace(
            model_id="cloud-model-2",
            model_name="new-embedding-model",
            is_active=True,
            mode="embedding",
            bifrost_params={"model": "openai/text-embedding-3-small"},
        )
        models = MagicMock()
        models.get_model.return_value = replacement
        profiles = MagicMock()
        profiles.get_active_route.return_value = "cloud_bifrost"
        profiles.get_cloud_selection.return_value = current
        profiles.count_indexed_documents.return_value = 12_345

        with (
            patch("console.main.model_service", return_value=models),
            patch("console.main.embedding_profile_service", return_value=profiles),
            patch(
                "console.main.embedding_config_response",
                return_value="confirmation",
            ) as response,
        ):
            result = await apply_embedding_config(
                _FormRequest(
                    {
                        "route_type": "cloud_bifrost",
                        "cloud_model_id": replacement.model_id,
                        "cloud_vector_dimensions": "1536",
                    }
                )
            )

        self.assertEqual(result, "confirmation")
        profiles.set_cloud_selection.assert_not_called()
        pending = response.call_args.kwargs["pending_change"]
        self.assertEqual(pending["document_count"], 12_345)
        self.assertEqual(pending["cloud_model_id"], replacement.model_id)

    def test_embedding_change_confirmation_defaults_to_no(self) -> None:
        """
        GIVEN an embedding model change that affects indexed documents.
        WHEN the Console renders the confirmation dialog.
        THEN the copy describes re-embedding and the default focus keeps the current
          configuration.
        """
        from console.main import templates

        rendered = templates.env.get_template(
            "admin/partials/embedding_config.html"
        ).render(
            models=[],
            selection=None,
            local_selection=None,
            active_route="cloud_bifrost",
            displayed_route="cloud_bifrost",
            downloaded_local_models=[],
            vector_dimensions=1536,
            error="",
            message="",
            pending_change={
                "document_count": 12_345,
                "route_type": "cloud_bifrost",
                "cloud_model_id": "cloud-model-2",
                "cloud_vector_dimensions": 1536,
            },
        )

        self.assertIn('role="alertdialog"', rendered)
        self.assertIn("12,345 documents", rendered)
        self.assertIn("requires re-embedding their stored chunks", rendered)
        self.assertIn("Parsing will not run again", rendered)
        self.assertIn("No, keep current configuration", rendered)
        self.assertIn("autofocus", rendered)
        self.assertIn("Yes, apply configuration", rendered)
        self.assertIn('data-embedding-decline autofocus', rendered)
        self.assertEqual(rendered.count('data-embedding-progress role="status"'), 2)


if __name__ == "__main__":
    unittest.main()
