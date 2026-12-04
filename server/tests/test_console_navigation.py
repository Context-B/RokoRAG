# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from jinja2 import Environment, FileSystemLoader, select_autoescape
import psycopg

from console.services.navigation_service import NavigationService
from console.services.setup_checklist_service import SetupChecklistError, SetupChecklistService, SetupStep
from console.main import index, watched_folders


PUBLIC_URLS = {
    "SIGNOZ_PUBLIC_URL": "http://localhost:18040",
    "BIFROST_PUBLIC_URL": "http://localhost:11400",
    "KEYCLOAK_PUBLIC_URL": "http://localhost:18050",
    "TRAEFIK_DASHBOARD_PUBLIC_URL": "http://localhost:18081/dashboard/",
}


class NavigationServiceTests(unittest.TestCase):
    def test_signoz_links_and_redirect_normalize_saved_base_urls(self):
        """
        GIVEN the console navigation fixtures used by this case.
        WHEN NavigationService().links() runs.
        THEN links['signoz'].url equals expected and response.status_code equals 303.
        """
        from console.main import signoz_ui
        for suffix in ('/logs', '/logs/'):
            with self.subTest(suffix=suffix), patch.dict('os.environ', {
                **PUBLIC_URLS, 'SIGNOZ_PUBLIC_URL': 'https://rokorag.example.com' + suffix,
                'ROKORAG_OBSERVABILITY_ENABLED': 'true',
            }, clear=True):
                links = {link.key:link for link in NavigationService().links(pipeline_administrator=True)}
                expected = 'https://rokorag.example.com/logs/'
                self.assertEqual(links['signoz'].url, expected)
                response = signoz_ui(MagicMock())
                self.assertEqual(response.status_code, 303)
                self.assertEqual(response.headers['location'], expected)

    def test_no_auth_link_uses_development_session_entry(self):
        """
        GIVEN the console navigation fixtures used by this case.
        WHEN NavigationService().links() runs.
        THEN no auth link uses development session entry.
        """
        with patch.dict('os.environ', PUBLIC_URLS, clear=True):
            links = {link.key:link for link in NavigationService().links(no_auth=True, pipeline_administrator=True)}
        self.assertEqual(links['bifrost'].url, '/admin/ai?tab=models')
        self.assertNotIn('Keycloak', links['traefik'].authentication)

    def test_builds_all_human_facing_service_links_from_public_urls(self) -> None:
        """
        GIVEN the console navigation fixtures used by this case.
        WHEN NavigationService.from_environment().links() runs.
        THEN set() equals the expected value and by_key['keycloak'].url equals the
          expected text.
        """
        with patch.dict(
            "os.environ",
            {
                "SIGNOZ_PUBLIC_URL": "https://signoz.example.test",
                "BIFROST_PUBLIC_URL": "https://bifrost.example.test",
                "KEYCLOAK_PUBLIC_URL": "https://identity.example.test",
                "TRAEFIK_DASHBOARD_PUBLIC_URL": "https://edge.example.test/dashboard/",
            },
            clear=True,
        ):
            links = NavigationService.from_environment().links(identity_administrator=True, pipeline_administrator=True)

        by_key = {link.key: link for link in links}
        self.assertEqual(
            set(by_key), {"backups", "signoz", "bifrost", "keycloak", "keycloak-advanced", "traefik"}
        )
        self.assertEqual(
            by_key["keycloak"].url,
            "https://identity.example.test/admin/master/console/#/rokorag/users",
        )
        self.assertEqual(by_key['keycloak'].name, 'Identity management')
        self.assertEqual(by_key['keycloak-advanced'].name, 'Advanced Identity Settings')
        self.assertEqual(by_key['keycloak-advanced'].url,
                         'https://identity.example.test/admin/master/console/#/master')
        keys = [link.key for link in links]
        self.assertEqual(keys.index('keycloak-advanced'), keys.index('keycloak') + 1)
        self.assertTrue(by_key["keycloak"].authentication_ready)
        self.assertTrue(by_key["signoz"].authentication_ready)
        self.assertEqual(
            by_key["signoz"].authentication,
            "Shared sign-in; read-only logs and telemetry",
        )
        self.assertTrue(by_key["bifrost"].authentication_ready)
        self.assertTrue(by_key["traefik"].authentication_ready)
        self.assertEqual(by_key['backups'].url, '/services/backups')

    def test_rejects_unsafe_public_url_schemes(self) -> None:
        """
        GIVEN the console navigation fixtures used by this case.
        WHEN NavigationService().links() runs.
        THEN ValueError is raised.
        """
        for variable in PUBLIC_URLS:
            if variable == 'BIFROST_PUBLIC_URL':
                continue  # Retired gateway UI; models use the Console origin.
            with self.subTest(variable=variable), patch.dict(
                'os.environ', {**PUBLIC_URLS, variable: 'javascript:alert(1)'}, clear=True
            ), self.assertRaises(ValueError):
                NavigationService().links(pipeline_administrator=True)

    def test_bifrost_links_to_the_administrative_ui(self) -> None:
        """
        GIVEN the console navigation fixtures used by this case.
        WHEN NavigationService.from_environment().links() runs.
        THEN by_key['bifrost'].url equals '/admin/ai?tab=models'.
        """
        with patch.dict("os.environ", PUBLIC_URLS, clear=True):
            by_key = {
                link.key: link for link in NavigationService.from_environment().links(pipeline_administrator=True)
            }

        self.assertEqual(
            by_key["bifrost"].url,
            "/admin/ai?tab=models",
        )


class DashboardTemplateTests(unittest.TestCase):
    def setUp(self) -> None:
        template_root = Path(__file__).parents[1] / "console" / "templates"
        self.environment = Environment(
            loader=FileSystemLoader(template_root),
            autoescape=select_autoescape(("html",)),
        )

        from types import SimpleNamespace
        self.environment.globals['request'] = SimpleNamespace(state=SimpleNamespace(csrf_token='',
            principal=SimpleNamespace(is_pipeline_administrator=True, is_indexing_administrator=True)))

    def test_watched_folders_opens_without_contacting_native(self):
        """
        GIVEN the console navigation case configured with arguments.
        WHEN render() runs.
        THEN the expected text appears in rendered and 'hx-trigger="load"' appears in
          rendered.
        """
        with patch('console.main.watched_folder_guidance', side_effect=AssertionError('Source discovery blocks on Native')), \
                patch('console.main.storage_connection_context', side_effect=AssertionError('Native unavailable')), \
                patch('console.main.templates.TemplateResponse') as response:
            watched_folders(MagicMock())
        arguments = response.call_args.kwargs
        rendered = self.environment.get_template(arguments['name']).render(**arguments['context'])
        self.assertIn('Loading locations and checking the Native Agent connection', rendered)
        self.assertIn('hx-trigger="load"', rendered)
        self.assertIn('hx-get="/admin/storage-sources/list"', rendered)
        self.assertNotIn('No file locations are configured.', rendered)

    def test_dashboard_links_every_human_facing_service(self) -> None:
        """
        GIVEN the console navigation fixtures used by this case.
        WHEN render() runs.
        THEN '>Dashboard</h2>' appears in rendered and 'bg-slate-900' is absent from
          rendered.
        """
        with patch.dict("os.environ", PUBLIC_URLS, clear=True):
            links = NavigationService().links(pipeline_administrator=True, identity_administrator=True)
        self.environment.globals["service_links"] = links

        rendered = self.environment.get_template("admin/dashboard.html").render(
            service_links=links
        )

        self.assertIn(">Dashboard</h2>", rendered)
        self.assertNotIn("bg-slate-900", rendered)
        self.assertIn("RokoRAG administration", rendered)
        self.assertIn("Index diagnostics", rendered)
        self.assertIn('href="/admin/index-diagnostics"', rendered)
        self.assertIn('href="/admin/native-agent"', rendered)
        self.assertIn("Native Agent diagnostics", rendered)
        self.assertNotIn(">Planned</span>", rendered)
        self.assertIn("Platform services", rendered)
        self.assertLess(rendered.index("Watched folders"), rendered.index("Pipeline Config"))
        self.assertNotIn('target="_blank"', rendered)
        for link in links:
            self.assertIn(link.name, rendered)
            self.assertIn(link.url, rendered)

    def test_setup_dialog_shows_remaining_links_and_optional_chat(self) -> None:
        """
        GIVEN the console navigation case configured with steps.
        WHEN render() runs.
        THEN setup dialog shows remaining links and optional chat.
        """
        steps = [SetupStep('Configure watched folders', '/admin/folders'),
                 SetupStep('Configure indexing model', '/admin/ai?tab=embeddings'),
                 SetupStep('Run the first Sync', '/admin/indexing'),
                 SetupStep('Configure chat client', '/admin/chat-clients', optional=True)]
        rendered = self.environment.get_template('admin/dashboard.html').render(
            service_links=[], setup_steps=steps, setup_error='')
        self.assertIn('Setup checklist (4 remaining)', rendered)
        self.assertIn('border-pink-500 bg-pink-200', rendered)
        self.assertIn('text-pink-950 hover:bg-pink-300', rendered)
        self.assertIn('id="setup-checklist-dialog"', rendered)
        for step in steps:
            self.assertIn(f'href="{step.href}"', rendered)
        self.assertEqual(rendered.count('Optional</span>'), 1)

        completed = self.environment.get_template('admin/dashboard.html').render(
            service_links=[], setup_steps=[], setup_error='')
        self.assertNotIn('setup-checklist-dialog', completed)
        self.assertNotIn('Setup checklist (', completed)

    def test_setup_error_is_not_presented_as_missing_configuration(self) -> None:
        """
        GIVEN the console navigation fixtures used by this case.
        WHEN render() runs.
        THEN setup error is not presented as missing configuration.
        """
        rendered = self.environment.get_template('admin/dashboard.html').render(
            service_links=[], setup_steps=[], setup_error='Setup status is unavailable.')
        self.assertIn('Setup status unavailable', rendered)
        self.assertIn('border-pink-500 bg-pink-200', rendered)
        self.assertIn('role="alert"', rendered)
        self.assertNotIn('Configure watched folders →', rendered)

    def test_dashboard_keeps_rendering_when_status_query_fails(self) -> None:
        """
        GIVEN the console navigation scenario where status query fails.
        WHEN index() runs.
        THEN dashboard keeps rendering when status query fails.
        """
        with patch('console.main.setup_checklist_service') as checklist, \
             patch('console.main.identity_bootstrap_service') as identity, \
             patch('console.main.NavigationService.from_environment') as navigation, \
             patch('console.main.templates.TemplateResponse') as render:
            checklist.return_value.remaining_steps.side_effect = SetupChecklistError('Setup status is unavailable.')
            identity.return_value.get_state.return_value.identity_mode = 'local'
            navigation.return_value.links.return_value = []
            index(MagicMock())
        context = render.call_args.kwargs['context']
        self.assertEqual(context['setup_steps'], [])
        self.assertEqual(context['setup_error'], 'Setup status is unavailable.')


    def test_gateway_navigation_is_static_html_without_script(self) -> None:
        """
        GIVEN the console navigation case configured with project root and dynamic
          config.
        WHEN dynamic_config.casefold() runs.
        THEN gateway navigation is static html without script.
        """
        project_root = Path(__file__).parents[1]
        dynamic_config = (
            project_root / "deployment" / "traefik" / "dynamic.yml"
        ).read_text(encoding="utf-8")

        self.assertIn('<nav aria-label="RokoRAG Console navigation"', dynamic_config)
        self.assertIn('position:sticky;top:0;z-index:2147483647', dynamic_config)
        self.assertNotIn('position:relative;z-index:2147483647', dynamic_config)
        self.assertIn('<a href="{{ env "CONSOLE_PUBLIC_URL" }}/"', dynamic_config)
        self.assertIn('>RokoRAG Console</a>', dynamic_config)
        self.assertNotIn('>Pipeline Config</a>', dynamic_config)
        self.assertNotIn('>Identity</a>', dynamic_config)
        self.assertNotIn("<script", dynamic_config.casefold())


    def test_signoz_ui_uses_admin_only_oidc_and_impersonation(self) -> None:
        """
        GIVEN the console navigation case configured with project root and signoz
          compose.
        WHEN read_text() runs.
        THEN signoz UI uses admin only OIDC and impersonation.
        """
        project_root = Path(__file__).parents[1]
        signoz_compose = (
            project_root / "deployment" / "signoz" / "compose.yaml"
        ).read_text(encoding="utf-8")
        app_compose = (
            project_root / "deployment" / "docker-compose.yml"
        ).read_text(encoding="utf-8")

        self.assertIn(
            "traefik.http.routers.signoz-ui.middlewares: "
            "rokorag-signoz-oidc@docker,rokorag-signoz-light-theme@file,"
            "rokorag-navigation@file",
            signoz_compose,
        )
        self.assertIn('SIGNOZ_IDENTN_IMPERSONATION_ENABLED: "true"', signoz_compose)
        self.assertIn('SIGNOZ_IDENTN_TOKENIZER_ENABLED: "false"', signoz_compose)
        self.assertIn('SIGNOZ_IDENTN_APIKEY_ENABLED: "false"', signoz_compose)
        self.assertIn('SIGNOZ_USER_ROOT_ENABLED: "true"', signoz_compose)
        self.assertIn("  signoz-authz:", app_compose)
        self.assertNotIn("OAUTH2_PROXY_ALLOWED_ROLES", app_compose)
        self.assertIn(
            "rokorag-signoz-oidc.chain.middlewares=rokorag-tool-headers@file,rokorag-signoz-auth",
            app_compose,
        )
        self.assertIn(
            "rokorag-signoz-auth.forwardauth.address="
            "http://rokorag:8000/gateway-auth/administrator",
            app_compose,
        )
        self.assertIn(
            "traefik.http.services.signoz-authz.loadbalancer.server.port=4180",
            app_compose,
        )
        self.assertNotIn("ports:\n      - \"${SIGNOZ_HOST_PORT", signoz_compose)

        dynamic_config = (
            project_root / "deployment" / "traefik" / "dynamic.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("rokorag-signoz-light-theme:", dynamic_config)
        self.assertIn(
            "if (theme === null) { theme = 'light'; "
            "localStorage.setItem(prefix + 'THEME', theme); }",
            dynamic_config,
        )

    def test_traefik_dashboard_is_disabled_by_default_and_uses_oidc_when_enabled(
        self,
    ) -> None:
        """
        GIVEN the console navigation scenario where enabled.
        WHEN read_text() runs.
        THEN traefik dashboard is disabled by default and uses OIDC when enabled.
        """
        project_root = Path(__file__).parents[1]
        compose = (project_root / "deployment" / "docker-compose.yml").read_text(
            encoding="utf-8"
        )
        dynamic_config = (
            project_root / "deployment" / "traefik" / "dynamic.yml"
        ).read_text(encoding="utf-8")

        self.assertNotIn("traefik-dashboard:", dynamic_config)
        self.assertIn(
            "traefik.enable=${TRAEFIK_DASHBOARD_ENABLED:-false}", compose
        )
        self.assertIn(
            "TRAEFIK_DASHBOARD_ENABLED: ${TRAEFIK_DASHBOARD_ENABLED:-false}",
            compose,
        )
        self.assertIn(
            "traefik.http.routers.traefik-dashboard.middlewares="
            "rokorag-oidc@docker,rokorag-navigation@file",
            compose,
        )

    def test_model_gateway_has_no_public_management_route(self):
        """
        GIVEN the console navigation case configured with root and stack.
        WHEN any() runs.
        THEN model gateway has no public management route.
        """
        import json
        root = Path(__file__).parents[1]
        stack = json.loads((root / 'deployment/swarm/stack.template.json').read_text())
        gateway = stack['services']['bifrost']
        self.assertEqual(gateway['deploy']['labels']['traefik.enable'], 'false')
        self.assertNotIn('ports', gateway)
        self.assertNotIn('GENERIC_CLIENT_ID', gateway['environment'])
        self.assertNotIn('DATABASE_SCHEMA', gateway['environment'])
        self.assertIn('BIFROST_MASTER_KEY', gateway['environment'])
        self.assertFalse(any(':4000' in port for port in stack['services']['traefik']['ports']))

    def test_console_base_defers_navigation_to_gateway_toolbar(self) -> None:
        """
        GIVEN the console navigation fixtures used by this case.
        WHEN render() runs.
        THEN '<header' is absent from base_template and 'aria-label="Console sections"'
          is absent from base_template.
        """
        base_template = self.environment.get_template("base.html").render()

        self.assertNotIn("<header", base_template)
        self.assertNotIn('aria-label="Console sections"', base_template)
        self.assertNotIn('aria-label="Platform services"', base_template)

    def test_logout_confirmation_posts_csrf_token(self) -> None:
        """
        GIVEN the console navigation fixtures used by this case.
        WHEN render() runs.
        THEN 'action="/auth/logout"' appears in rendered and 'value="csrf-token"'
          appears in rendered.
        """
        class State:
            csrf_token = "csrf-token"

        class Request:
            state = State()

        rendered = self.environment.get_template("auth/logout.html").render(
            request=Request()
        )

        self.assertIn('action="/auth/logout"', rendered)
        self.assertIn('value="csrf-token"', rendered)
        self.assertIn("Sign out of RokoRAG?", rendered)


class SetupChecklistServiceTests(unittest.TestCase):
    def setUp(self):
        patcher = patch('console.services.setup_checklist_service.backup_status', return_value={'protected': True})
        self.backup_status = patcher.start()
        self.addCleanup(patcher.stop)

    def test_backup_outage_keeps_required_recovery_step(self):
        """
        GIVEN the console navigation case configured with connection.
        WHEN remaining_steps() runs.
        THEN backup outage keeps required recovery step.
        """
        connection = MagicMock()
        connection.__enter__.return_value.cursor.return_value.__enter__.return_value.fetchone.return_value = (True, True, True, True)
        self.backup_status.side_effect = OSError('unavailable')
        with patch('console.services.setup_checklist_service.psycopg.connect', return_value=connection):
            self.assertEqual(SetupChecklistService('postgresql://unused').remaining_steps(),
                [SetupStep('Configure and verify database recovery', '/services/backups')])

    def test_checklist_recognizes_finished_syncs_and_saved_chat_clients(self) -> None:
        """
        GIVEN sync history and local or remote chat clients stored independently,
        WHEN the dashboard evaluates its checklist query,
        THEN finished syncs count and any saved client clears the chat reminder.
        """
        import sqlite3
        connection = MagicMock()
        cursor = connection.__enter__.return_value.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = (True, True, True, True)
        with patch('console.services.setup_checklist_service.psycopg.connect', return_value=connection):
            SetupChecklistService('postgresql://unused').remaining_steps()
        sql = cursor.execute.call_args.args[0]
        with sqlite3.connect(':memory:') as db:
            db.executescript("""
                ATTACH DATABASE ':memory:' AS crawl;
                ATTACH DATABASE ':memory:' AS ai;
                ATTACH DATABASE ':memory:' AS indexing;
                CREATE TABLE crawl.folders(source_id, is_active);
                CREATE TABLE crawl.storage_sources(id, is_active);
                CREATE TABLE ai.embedding_profiles(is_default, is_active);
                CREATE TABLE ai.chat_clients(id);
                CREATE TABLE ai.local_claude_setup(complete);
                CREATE TABLE ai.local_chatgpt_setup(complete);
                CREATE TABLE indexing.bulk_index_jobs(status, folder_id, failed_count,
                    error_message, discovery_completed_at, completed_count, upsert_count, delete_count);
            """)
            for table in ('ai.chat_clients', 'ai.local_claude_setup', 'ai.local_chatgpt_setup'):
                with self.subTest(table=table):
                    self.assertFalse(db.execute(sql).fetchone()[3])
                    # A saved connection already appears on Chat clients during verification.
                    db.execute(f'INSERT INTO {table} VALUES (0)')
                    self.assertTrue(db.execute(sql).fetchone()[3])
                    db.execute(f'DELETE FROM {table}')
            for row, expected in [
                (('completed', 'folder', 0, None, 'done', 10, 10, 0), True),
                (('failed', 'folder', 1, None, 'done', 3388, 3388, 0), True),
                (('failed', 'folder', 1, None, 'done', 9, 10, 0), False),
                (('failed', 'folder', 1, None, None, 10, 10, 0), False),
                (('failed', 'folder', 1, 'scan failed', 'done', 10, 10, 0), False),
                (('cancelled', 'folder', 1, None, 'done', 10, 10, 0), False),
                (('running', 'folder', 0, None, 'done', 10, 10, 0), False),
                (('completed', None, 0, None, 'done', 10, 10, 0), False),
            ]:
                with self.subTest(row=row):
                    db.execute('DELETE FROM indexing.bulk_index_jobs')
                    db.execute('INSERT INTO indexing.bulk_index_jobs VALUES (?,?,?,?,?,?,?,?)', row)
                    self.assertEqual(bool(db.execute(sql).fetchone()[2]), expected)

    def test_completed_steps_disappear_but_optional_chat_remains(self) -> None:
        """
        GIVEN the console navigation case configured with connection.
        WHEN remaining_steps() runs.
        THEN completed steps disappear but optional chat remains.
        """
        connection = MagicMock()
        connection.__enter__.return_value.cursor.return_value.__enter__.return_value.fetchone.return_value = (
            True, True, True, False)
        with patch('console.services.setup_checklist_service.psycopg.connect', return_value=connection):
            steps = SetupChecklistService('postgresql://unused').remaining_steps()
        self.assertEqual(steps, [SetupStep('Configure chat client', '/admin/chat-clients', optional=True)])

    def test_unfinished_core_steps_and_completed_checklist(self) -> None:
        """
        GIVEN the console navigation case configured with connection and cursor.
        WHEN remaining_steps() runs.
        THEN len() equals 4 and [step.optional for step in steps] equals [False, False,
          False, True].
        """
        connection = MagicMock()
        cursor = connection.__enter__.return_value.cursor.return_value.__enter__.return_value
        with patch('console.services.setup_checklist_service.psycopg.connect', return_value=connection):
            cursor.fetchone.return_value = (False, False, False, False)
            steps = SetupChecklistService('postgresql://unused').remaining_steps()
            self.assertEqual(len(steps), 4)
            self.assertEqual([step.optional for step in steps], [False, False, False, True])
            cursor.fetchone.return_value = (True, True, True, True)
            self.assertEqual(SetupChecklistService('postgresql://unused').remaining_steps(), [])
        sql = cursor.execute.call_args.args[0]
        self.assertIn("status = 'completed'", sql)
        self.assertIn('f.is_active AND s.is_active', sql)

    def test_database_failure_does_not_look_like_completed_setup(self) -> None:
        """
        GIVEN the console navigation fixtures used by this case.
        WHEN psycopg.OperationalError() runs.
        THEN database failure does not look like completed setup.
        """
        with patch('console.services.setup_checklist_service.psycopg.connect',
                   side_effect=psycopg.OperationalError('Database unavailable')):
            with self.assertRaises(SetupChecklistError):
                SetupChecklistService('postgresql://unused').remaining_steps()


if __name__ == "__main__":
    unittest.main()
