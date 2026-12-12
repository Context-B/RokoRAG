# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Exercise Native storage management across the Console and backend.

The tests use isolated service doubles and temporary files to verify request
authorization, source state and rendered administrator controls.
"""
from __future__ import annotations

import hashlib
import asyncio
from io import BytesIO
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID, uuid4
from urllib.error import HTTPError

from fastapi import HTTPException
from jinja2 import Environment, FileSystemLoader, select_autoescape
from starlette.requests import Request

from app.api.routes import crawl
from app.services import console_storage_authorization as authorization
from app.services.native_storage_service import NativeStorageService, NativeStorageError
from app.dataservices.storage_source_service import StorageSourceNotFoundError, StorageSourceRecord
from app.dataservices.native_root_configuration_service import DesiredNativeRoot
from console.services.indexing_service import IndexingService, IndexingServiceError, StorageSourceResult
from console import main as console_ui
from shared.console_request_context import console_storage_headers


def native_source(lifecycle='Inactive', revision=1):
    return dict(sourceId=str(uuid4()), displayName='Documents', provider='LocalNtfs', locatorKind='LocalPath',
                configuredPath='C:\\Documents', authenticationMode='ServiceContext', revision=revision,
                lifecycle=lifecycle, activationReasonCode=None, status=None)


def desired_root(source_id=None, *, active=False, revision=1, watched_folder_count=0):
    return DesiredNativeRoot(source_id or uuid4(), 'Documents', 'local_ntfs', 'local_path',
                             'C:\\Documents', 'service_context', revision, active,
                             watched_folder_count)


class NativeStorageTests(unittest.TestCase):
    @staticmethod
    def legacy_source(source_id, *, watched_folder_count=0):
        return StorageSourceRecord(
            source_id=source_id,
            display_name="Brother",
            source_type="smb",
            runtime_path=f"/data/rokorag/sources/{source_id}",
            source_location="//examplehost/Brother",
            auth_mode="password",
            is_active=True,
            health_status="unknown",
            health_message="Waiting for mount.",
            watched_folder_count=watched_folder_count,
        )

    def test_list_native_sources_preserves_ids_and_does_not_probe_them(self):
        """
        GIVEN the native storage console case configured with native and root.
        WHEN str() runs.
        THEN list native sources preserves IDs and does not probe them.
        """
        native = NativeStorageService.source(native_source('Pending', 3))
        root = desired_root(UUID(native['source_id']), active=True, revision=3)
        raw = native_source('Pending', 3) | {'sourceId': native['source_id']}
        with patch.object(crawl, 'native_storage_enabled', return_value=True), patch.object(crawl, 'NativeStorageService') as client, patch.object(crawl, 'NativeRootConfigurationService') as desired, patch.object(crawl, 'StorageSourceService') as legacy, patch.object(crawl, 'MountIdentityService') as mounts:
            client.return_value.ensure_hydrated.return_value = {'configurationRevision': 1, 'sources': [raw]}
            client.source.side_effect = NativeStorageService.source
            desired.return_value.list_roots.return_value = (root,)
            legacy.return_value.list_sources.return_value = []
            result = crawl.storage_sources()
            self.assertEqual(str(result[0].source_id), native['source_id'])
            self.assertEqual(result[0].lifecycle, 'Pending')
            self.assertFalse(result[0].can_browse)
            mounts.assert_not_called()
            client.return_value.ensure_hydrated.assert_called_once()

    def test_create_sends_agent_configuration_revision_and_service_account(self):
        """
        GIVEN the native storage console case configured with source and client.
        WHEN client.create_source() runs.
        THEN result['source_id'] equals source['sourceId'] and result['lifecycle']
          equals 'Inactive'.
        """
        source = native_source()
        client = NativeStorageService()
        client.request = Mock(side_effect=[{'configurationRevision': 12}, source])
        values = SimpleNamespace(display_name='Documents', source_type='local_ntfs', source_location='C:\\Documents',
                                 auth_mode='service_context', secret_reference=None)
        result = client.create_source(values)
        self.assertEqual(result['source_id'], source['sourceId'])
        self.assertEqual(result['lifecycle'], 'Inactive')
        body = client.request.call_args.kwargs['body']
        self.assertEqual(body['expectedConfigurationRevision'], 12)
        self.assertEqual(body['authenticationMode'], 'ServiceContext')

    def test_unsupported_credentials_are_not_sent_to_agent(self):
        """
        GIVEN the native storage console case configured with client and values.
        WHEN str() runs.
        THEN unsupported credentials are not sent to agent.
        """
        client = NativeStorageService()
        client.request = Mock()
        values = SimpleNamespace(source_type='smb', auth_mode='password', secret_reference='sensitive-reference')
        with self.assertRaises(NativeStorageError) as error:
            client.create_source(values)
        self.assertEqual(error.exception.status, 422)
        self.assertNotIn('sensitive-reference', str(error.exception))
        client.request.assert_not_called()

    def test_drive_relative_paths_are_rejected_before_agent_request(self):
        """
        GIVEN the native storage console fixtures used by this case.
        WHEN NativeStorageService.settings() runs.
        THEN drive relative paths are rejected before agent request.
        """
        for source_type in ('local_ntfs', 'mapped_drive'):
            for path in ('D:Documents', 'Documents', '\\Documents'):
                with self.subTest(source_type=source_type, path=path):
                    client = NativeStorageService()
                    client.request = Mock()
                    values = SimpleNamespace(source_type=source_type, source_location=path,
                                             auth_mode='service_context', secret_reference=None)
                    with self.assertRaisesRegex(NativeStorageError, 'absolute drive path'):
                        client.create_source(values)
                    client.request.assert_not_called()
            for path, expected in [('D:', 'D:\\'), (' d: ', 'd:\\')]:
                values = SimpleNamespace(display_name='Drive', source_type=source_type, source_location=path,
                                         auth_mode='service_context', secret_reference=None)
                self.assertEqual(NativeStorageService.settings(values)['configuredPath'], expected)
        for path in ('D:\\', 'D:/', 'D:\\Documents'):
            values = SimpleNamespace(display_name='Drive D', source_type='local_ntfs', source_location=path,
                                     auth_mode='service_context', secret_reference=None)
            self.assertEqual(NativeStorageService.settings(values)['configuredPath'], path)

    def test_activation_uses_displayed_revision_and_never_retries_conflict(self):
        """
        GIVEN the native storage console case configured with client.
        WHEN str() runs.
        THEN activation uses displayed revision and never retries conflict.
        """
        client = NativeStorageService()
        client.request = Mock(side_effect=NativeStorageError('Refresh and try again.', 409))
        source_id = str(uuid4())
        with self.assertRaises(NativeStorageError):
            client.action(source_id, 'activate', 7)
        client.request.assert_called_once_with('POST', f'/{source_id}:activate', {'expectedSourceRevision': 7})





    def test_edit_preserves_credential_reference_and_uses_observed_revision(self):
        """
        GIVEN the native storage console case configured with source and client.
        WHEN client.update_source() runs.
        THEN edit preserves credential reference and uses observed revision.
        """
        source = native_source('Failed', 4)
        client = NativeStorageService()
        client.request = Mock(return_value=source)
        values = SimpleNamespace(display_name='Changed', source_type='local_ntfs', source_location='C:\\Changed',
                                 auth_mode='service_context', secret_reference=None, revision=3)
        client.update_source(source['sourceId'], values)
        body = client.request.call_args.args[2]
        self.assertEqual(body['expectedSourceRevision'], 3)
        self.assertNotIn('credentialId', body)
        self.assertNotIn('replaceCredentialId', body)

    def test_native_failure_reports_desired_root_as_disconnected(self):
        """
        GIVEN the native storage console fixtures used by this case.
        WHEN desired_root() runs.
        THEN native failure reports desired root as disconnected.
        """
        root = desired_root(active=True)
        with patch.object(crawl, 'native_storage_enabled', return_value=True), \
                patch.object(crawl, 'NativeStorageService') as client, \
                patch.object(crawl, 'NativeRootConfigurationService') as desired, \
                patch.object(crawl, 'StorageSourceService') as legacy:
            desired.return_value.list_roots.return_value = (root,)
            client.return_value.ensure_hydrated.side_effect = NativeStorageError('Agent unavailable')
            legacy.return_value.list_sources.return_value = []
            result = crawl.storage_sources()
        self.assertEqual(result[0].lifecycle, 'Disconnected')
        self.assertEqual(result[0].source_id, root.source_id)

    def test_legacy_network_source_is_reported_as_disconnected(self):
        """
        GIVEN the native storage console case configured with source ID.
        WHEN self.legacy_source() runs.
        THEN legacy network source is reported as disconnected.
        """
        source_id = uuid4()
        with patch.object(
            crawl, "native_storage_enabled", return_value=True
        ), patch.object(crawl, "NativeStorageService") as native, patch.object(
            crawl, "NativeRootConfigurationService"
        ) as desired, patch.object(
            crawl, "StorageSourceService"
        ) as legacy:
            native.return_value.ensure_hydrated.return_value = {
                'configurationRevision': 1, 'sources': []}
            desired.return_value.list_roots.return_value = ()
            legacy.return_value.list_sources.return_value = [
                self.legacy_source(source_id)
            ]

            result = crawl.storage_sources()

        self.assertEqual(result[0].lifecycle, "Disconnected")
        self.assertEqual(result[0].health_status, "disconnected")
        self.assertFalse(result[0].can_browse)
        self.assertIn("not registered with the Native Agent", result[0].health_message)

    def test_remove_disconnected_source_uses_database_registry(self):
        """
        GIVEN the native storage console case configured with source ID.
        WHEN self.legacy_source() runs.
        THEN remove disconnected source uses database registry.
        """
        source_id = uuid4()
        source = self.legacy_source(source_id)
        with patch.object(
            crawl, "native_storage_enabled", return_value=True
        ), patch.object(
            crawl, "is_native_source", return_value=False
        ), patch.object(crawl, "NativeRootConfigurationService") as desired, patch.object(
            crawl, "StorageSourceService") as legacy, patch.object(
            crawl, "NativeStorageService"
        ) as native:
            desired.return_value.get_root.side_effect = StorageSourceNotFoundError()
            legacy.return_value.remove_source.return_value = source

            result = crawl.storage_action(
                source_id, "remove", SimpleNamespace(revision=0)
            )

        self.assertEqual(result.source_id, source_id)
        legacy.return_value.remove_source.assert_called_once_with(source_id)
        native.return_value.action.assert_not_called()


    def test_remote_error_body_is_not_exposed_and_pairing_metadata_is_checked(self):
        """
        GIVEN the native storage console case configured with identity.
        WHEN NativeStorageService().request() runs.
        THEN remote error body is not exposed and pairing metadata is checked.
        """
        identity = {'protocol_version': 2, 'role': 'console'}
        with tempfile.TemporaryDirectory() as directory:
            identity_path = Path(directory) / 'identity.json'
            pairing_path = Path(directory) / 'pairing.json'
            identity_path.write_text(json.dumps(identity))
            pairing_path.write_text(json.dumps(identity))
            with patch.dict('os.environ', {'ROKORAG_NATIVE_ROLE_FILE': str(identity_path), 'ROKORAG_NATIVE_PAIRING_FILE': str(pairing_path)}), patch.object(NativeStorageService, 'ensure_hydrated'), patch('app.services.native_storage_service.PairingClient') as transport:
                transport.return_value.exchange.return_value = (409, b'{"private_key":"secret-response"}')
                with self.assertRaises(NativeStorageError) as error:
                    NativeStorageService().request('GET')
                self.assertEqual(error.exception.status, 409)
                self.assertNotIn('secret-response', str(error.exception))
                transport.return_value.exchange.return_value = (412, b'{"private_key":"secret-response"}')
                with self.assertRaises(NativeStorageError) as error:
                    NativeStorageService().request('GET')
                self.assertEqual(error.exception.status, 412)
                self.assertIn('file still exists at the displayed path', str(error.exception))
                self.assertNotIn('secret-response', str(error.exception))
    def test_local_transport_setup_failure_is_logged_and_chained(self):
        """
        GIVEN the native storage console fixtures used by this case.
        WHEN str() runs.
        THEN local transport setup failure is logged and chained.
        """
        with tempfile.TemporaryDirectory() as directory:
            identity_path = Path(directory) / 'identity.json'
            pairing_path = Path(directory) / 'pairing.json'
            identity_path.write_text('not-json')
            pairing_path.write_text('{}')
            with patch.dict('os.environ', {
                    'ROKORAG_NATIVE_ROLE_FILE': str(identity_path),
                    'ROKORAG_NATIVE_PAIRING_FILE': str(pairing_path),
                }), self.assertLogs('app.services.native_storage_service', level='ERROR') as logs, \
                    self.assertRaises(NativeStorageError) as raised:
                NativeStorageService()._exchange('GET')
        self.assertIsInstance(raised.exception.__cause__, ValueError)
        self.assertIn('Native gateway is not configured', '\n'.join(logs.output))

    def test_binary_download_uses_range_and_verified_etag(self):
        """
        GIVEN the native storage console case configured with identity.
        WHEN output.getvalue() runs.
        THEN binary download uses range and verified etag.
        """
        identity = {'protocol_version': 2, 'role': 'console'}
        with tempfile.TemporaryDirectory() as directory:
            identity_path = Path(directory) / 'identity.json'
            pairing_path = Path(directory) / 'pairing.json'
            identity_path.write_text(json.dumps(identity))
            pairing_path.write_text(json.dumps(identity))
            etag = 'a' * 64
            output = BytesIO()
            def stream(method, path, destination, *, headers, progress):
                destination.write(b'hello')
                progress(5)
                return 206, {'content-range':'bytes 0-4/5', 'etag':f'"{etag}"'}, b'', 5
            with patch.dict('os.environ', {'ROKORAG_NATIVE_ROLE_FILE': str(identity_path),
                    'ROKORAG_NATIVE_PAIRING_FILE': str(pairing_path)}), \
                    patch.object(NativeStorageService, 'ensure_hydrated'), \
                    patch('app.services.native_storage_service.PairingClient') as transport:
                transport.return_value.exchange_stream.side_effect = stream
                progress = Mock()
                result = NativeStorageService().download_content(str(uuid4()), 'folder/a file.pdf', etag,
                                                                 output, progress=progress)
            self.assertEqual(output.getvalue(), b'hello')
            self.assertEqual(result['size'], 5)
            request = transport.return_value.exchange_stream.call_args
            self.assertIn('path=folder%2Fa+file.pdf', request.args[1])
            self.assertEqual(request.kwargs['headers']['Range'], 'bytes=0-')
            self.assertEqual(request.kwargs['headers']['If-Match'], f'"{etag}"')
            progress.assert_called_once_with(5)


class ConsoleStorageAuthorizationTests(unittest.TestCase):
    def authorize(self, roles, csrf='csrf', method='POST'):
        request = Request({'type': 'http', 'method': method, 'path': '/', 'headers': [
            (b'x-rokorag-console-session', b'session'), (b'x-rokorag-console-csrf', csrf.encode())]})
        with patch.object(authorization, 'settings', SimpleNamespace(environment='production', database_url='unused')), patch.object(authorization.psycopg, 'connect') as connect:
            connect.return_value.__enter__.return_value.execute.return_value.fetchone.return_value = (
                roles, hashlib.sha256(b'csrf').hexdigest(), 'https://identity.example', 'user-1', 'admin', uuid4()) if roles is not None else None
            authorization.require_storage_administrator(request)

    def test_admin_and_csrf_required_for_mutations(self):
        """
        GIVEN the native storage console fixtures used by this case.
        WHEN self.authorize() runs.
        THEN HTTPException is raised and error.exception.status_code equals 403.
        """
        for roles, csrf in [(None, 'csrf'), (['reader'], 'csrf'), (['rokorag-indexing-admin'], 'wrong')]:
            with self.subTest(roles=roles, csrf=csrf), self.assertRaises(HTTPException) as error:
                self.authorize(roles, csrf)
            self.assertEqual(error.exception.status_code, 403)
        self.authorize(['rokorag-indexing-admin'])
        self.authorize(['rokorag-indexing-admin'], '', method='GET')

    def test_stale_session_requires_revalidation_before_dispatch(self):
        """GIVEN a live session whose role snapshot expires during a Console action,
        WHEN the Console refreshes and submits the original protected request,
        THEN retained access runs once and revoked access never runs.
        """
        from shared.permissions import INDEXING_ADMIN_ROLE

        token = console_storage_headers.set({'X-RokoRAG-Console-Session': 'session',
                                             'X-RokoRAG-Console-CSRF': 'csrf'})
        try:
            for refreshed_roles in ([INDEXING_ADMIN_ROLE], []):
                with self.subTest(roles=refreshed_roles), patch.object(authorization.psycopg, 'connect') as db, patch(
                    'console.services.backend_authorization.OidcAuthService.from_environment'
                ) as auth:
                    cursor = db.return_value.__enter__.return_value.execute.return_value
                    fields = (hashlib.sha256(b'csrf').hexdigest(), 'issuer', 'user', 'admin', uuid4())
                    cursor.fetchone.side_effect = [(None, *fields), (refreshed_roles, *fields)]
                    performed = []

                    def dispatch(req, timeout):
                        """Translate the real dependency outcome to an HTTP response before recording a mutation."""
                        headers = [(k.lower().encode(), v.encode()) for k, v in req.header_items()]
                        request = Request(dict(type='http', method=req.method, path='/', headers=headers))
                        try:
                            authorization.require_storage_administrator(request)
                        except HTTPException as error:
                            raise HTTPError(req.full_url, error.status_code, 'Forbidden',
                                            error.headers or {}, BytesIO(b'{}')) from error
                        performed.append(req.method)
                        return BytesIO(b'{"ok":true}')

                    with patch('console.services.indexing_service.urlopen', side_effect=dispatch):
                        client = IndexingService('http://rokorag')
                        if refreshed_roles:
                            self.assertEqual(client.clear_completed_counters(), {'ok': True})
                        else:
                            with self.assertRaisesRegex(IndexingServiceError, 'HTTP 403'):
                                client.clear_completed_counters()
                    self.assertEqual(performed, ['POST'] if refreshed_roles else [])
                    auth.return_value.authenticate.assert_called_once_with('session')
        finally:
            console_storage_headers.reset(token)

    def test_chat_denial_without_challenge_is_final(self):
        """GIVEN a chat approval denied after a current permission check,
        WHEN the backend returns an ordinary forbidden response,
        THEN the Console reports the denial without attempting the approval again.
        """
        from console.chat_clients import _post_chat

        denied = HTTPError('http://rokorag/approval', 403, 'Forbidden', {}, BytesIO(b'{}'))
        with patch('console.chat_clients.urlopen', side_effect=denied) as opener:
            result = _post_chat(denied.url, {}, {'X-RokoRAG-Console-Session': 'session'})
            self.assertEqual(result, (403, {}))
            self.assertEqual(opener.call_count, 1)

    def test_request_identity_is_forwarded_to_protected_apis(self):
        """
        GIVEN the native storage console case configured with context.
        WHEN opener.call_args.args[0].get_header() runs.
        THEN request identity is forwarded to protected apis.
        """
        context = console_storage_headers.set({'X-RokoRAG-Console-Session': 'session'})
        try:
            with patch('console.services.indexing_service.urlopen') as opener:
                opener.return_value.__enter__.return_value.read.return_value = b'{}'
                client = IndexingService('http://rokorag')
                client.storage_capabilities()
                self.assertEqual(opener.call_args.args[0].get_header('X-rokorag-console-session'), 'session')
                client._request('/indexing/anything', 'test', 'GET')
                self.assertEqual(opener.call_args.args[0].get_header('X-rokorag-console-session'), 'session')
                client._request('/health', 'test', 'GET')
                self.assertIsNone(opener.call_args.args[0].get_header('X-rokorag-console-session'))
        finally:
            console_storage_headers.reset(context)


class NativeStorageTemplateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.templates = Environment(loader=FileSystemLoader('console/templates'), autoescape=select_autoescape(['html']))
        cls.templates.globals['supported_include_patterns'] = console_ui.templates.env.globals['supported_include_patterns']

    def test_native_source_switch_reflects_lifecycle_and_pending_state(self):
        """
        GIVEN the native storage console fixtures used by this case.
        WHEN render() runs.
        THEN 'every ' is absent from html and 'sourcesChanged from:body' appears in
          html.
        """
        for lifecycle in ('Inactive', 'Pending', 'Active', 'Failed'):
            data = NativeStorageService.source(native_source(lifecycle))
            data.pop('probe_message')
            source = StorageSourceResult(**data)
            displayed = source.lifecycle
            html = self.templates.get_template('admin/partials/storage_source_list.html').render(sources=[source])
            self.assertNotIn('every ', html)
            self.assertIn('sourcesChanged from:body', html)
            self.assertIn('role="switch"', html)
            switch = html.split('role="switch"', 1)[1].split('>', 1)[0]
            self.assertEqual('\n                checked' in switch, displayed in ('Pending', 'Active', 'Disconnected'))
            self.assertEqual('\n                disabled' in switch, displayed == 'Pending')
            self.assertIn('aria-label="Enabled"', switch)
            expected_action = 'deactivate' if displayed in ('Pending', 'Active', 'Disconnected') else 'activate'
            self.assertIn(f'/{source.source_id}/{expected_action}', html)
            self.assertNotIn('hx-confirm=', switch)
            self.assertEqual('data-location-check="enable"' in switch, expected_action == 'activate')
            expected_status = {'Inactive': 'Disabled', 'Pending': 'Checking connectivity',
                               'Active': 'Connected', 'Disconnected': 'Connection issue'}[displayed]
            self.assertIn(f'Status: {expected_status}', html)
            self.assertNotIn('>Activate</button>', html)
            self.assertNotIn('>Deactivate</button>', html)
            self.assertNotIn('>Retry</button>', html)
            self.assertNotIn('>Sync</button>', html)
            self.assertIn(f'id="folder-list-{source.source_id}"', html)
            self.assertEqual('>Retry connection</button>' in html, displayed == 'Disconnected')
            self.assertIn('Test access', html)
            self.assertIn('"revision": 1', html)

    def test_native_dialog_offers_only_implemented_providers_and_auth(self):
        """
        GIVEN the native storage console case configured with values.
        WHEN render() runs.
        THEN 'value="local_ntfs"' appears in html and 'value="mapped_drive"' appears in
          html.
        """
        values = SimpleNamespace(display_name='', source_type='local_ntfs', source_location='', auth_mode='service_context')
        html = self.templates.get_template('admin/partials/add_storage_source_dialog.html').render(
            values=values, native_storage=True, storage_available=True)
        self.assertIn('value="local_ntfs"', html)
        self.assertIn('value="mapped_drive"', html)
        self.assertIn('value="service_context"', html)
        self.assertNotIn('value="nfs"', html)
        self.assertNotIn('name="secret_reference"', html)
        self.assertIn('New locations start Disabled', html)

    def test_location_explanation_and_connectivity_dialog_do_not_imply_full_drive_indexing(self):
        """
        GIVEN the native storage console fixtures used by this case.
        WHEN render() runs.
        THEN 'Available locations' appears in html and
          'id="location-connectivity-dialog"' appears in html.
        """
        html = self.templates.get_template('admin/watched_folders.html').render(sources=[], folders=[])
        self.assertIn('Available locations', html)
        self.assertIn('id="location-connectivity-dialog"', html)
        self.assertIn('Checking connectivity', html)
        self.assertIn('does not select the whole drive or share for indexing', html)
        self.assertNotIn('Add Watched Root', html)

    def test_failed_connectivity_has_a_useful_reason_and_keeps_location_enabled(self):
        """
        GIVEN the native storage console case configured with source.
        WHEN render() runs.
        THEN failed connectivity has a useful reason and keeps location enabled.
        """
        value = native_source('Failed')
        value['activationReasonCode'] = 'ACCESS_DENIED'
        source = StorageSourceResult(**NativeStorageService.source(value))
        html = self.templates.get_template('admin/partials/storage_source_list.html').render(sources=[source])
        self.assertIn('Status: Connection issue', html)
        self.assertIn('does not have permission to read this location', html)
        switch = html.split('role="switch"', 1)[1].split('>', 1)[0]
        self.assertIn('\n                checked', switch)
        self.assertIn('Retry connection', html)

    def test_disconnected_legacy_smb_can_be_reconnected_or_removed(self):
        """
        GIVEN the native storage console case configured with source ID and source.
        WHEN render() runs.
        THEN '>Status: Connection issue</span>' appears in html and 'Legacy Docker
          source' appears in html.
        """
        source_id = uuid4()
        source = StorageSourceResult(
            source_id=str(source_id),
            display_name="Brother",
            source_type="smb",
            source_location="//examplehost/Brother",
            watched_folder_count=0,
            health_status="disconnected",
            health_message="This legacy source is not registered with the Native Agent.",
            lifecycle="Disconnected",
            can_browse=False,
        )

        html = self.templates.get_template(
            'admin/partials/storage_source_list.html'
        ).render(sources=[source])

        self.assertIn('>Status: Connection issue</span>', html)
        self.assertIn('Legacy Docker source', html)
        self.assertIn(f'/admin/storage-sources/{source_id}/reconnect', html)
        self.assertIn('previous Docker credential will not be used', html)
        self.assertIn(f'/admin/storage-sources/{source_id}/remove', html)
        self.assertIn('database record; files on the share will not be changed', html)

    def test_unpaired_dialog_and_submission_never_use_legacy_creation(self):
        """
        GIVEN the native storage console case configured with request.
        WHEN console_ui.storage_source_dialog_response() runs.
        THEN b'pairing is incomplete' appears in response.body and b'type="submit"
          disabled' appears in response.body.
        """
        request = Request({'type': 'http', 'method': 'GET', 'path': '/admin/storage-sources/new', 'headers': []})
        with patch.object(console_ui, 'indexing_service') as service:
            service.return_value.storage_capabilities.return_value = {'native': False, 'connected': False}
            response = console_ui.storage_source_dialog_response(request)
            self.assertIn(b'pairing is incomplete', response.body)
            self.assertIn(b'type="submit" disabled', response.body)
            self.assertNotIn(b'name="secret_reference"', response.body)
            self.assertNotIn(b'Username/password', response.body)
            submission = Mock()
            submission.form = AsyncMock(return_value={'source_type':'smb','auth_mode':'password'})
            submission.scope = request.scope
            response = asyncio.run(console_ui.create_storage_source(submission))
            self.assertIn(b'pairing is incomplete', response.body)
            service.return_value.create_storage_source.assert_not_called()

    def test_credential_authorization_dialog_launches_native_agent_without_secret_fields(self):
        """
        GIVEN the native storage console case configured with request ID.
        WHEN render() runs.
        THEN 'Credentials required' appears in html and the expected value appears in
          html.
        """
        request_id = uuid4()
        html = self.templates.get_template('admin/partials/storage_source_list.html').render(
            sources=[], native_connected=True,
            credential_authorization={'requestId': str(request_id), 'source_id': str(uuid4()),
                'revision': 4, 'launchUri': f'rokorag-native:credentials?request={request_id}',
                'expiresAt': '2026-09-10T12:00:00Z'})
        self.assertIn('Credentials required', html)
        self.assertIn(f'href="rokorag-native:credentials?request={request_id}"', html)
        self.assertNotIn('type="password"', html)
        self.assertNotIn('name="username"', html)

    def test_agent_credential_reason_is_exposed_only_as_a_boolean(self):
        """
        GIVEN the native storage console fixtures used by this case.
        WHEN NativeStorageService.source() runs.
        THEN agent credential reason is exposed only as a boolean.
        """
        value = native_source('Failed', 4)
        value['activationReasonCode'] = 'CREDENTIAL_REQUIRED'
        result = NativeStorageService.source(value)
        self.assertTrue(result['credentials_required'])
        self.assertIn('needs credentials', result['health_message'])
        self.assertNotIn('username', result)
        self.assertNotIn('password', result)
    def test_status_snapshot_updates_counts_without_loading_folder_browser(self):
        """
        GIVEN the native storage console case configured with request and source.
        WHEN console_ui.storage_source_status() runs.
        THEN status snapshot updates counts without loading folder browser.
        """
        from console.services.watched_folder_service import WatchedFolderError
        request = Request({'type': 'http', 'method': 'GET', 'path': '/admin/storage-sources/status', 'headers': []})
        source = SimpleNamespace(**NativeStorageService.source(native_source('Active', 2)))
        folder = SimpleNamespace(folder_id='folder-one', source_id=source.source_id, indexed_files=37)
        with patch.object(console_ui, 'watched_folder_service') as service, patch.object(console_ui, 'storage_connection_context', return_value={'native_connected': True}):
            service.return_value.storage_sources.return_value = [source]
            service.return_value.list_folders.return_value = [folder]
            response = console_ui.storage_source_status(request)
            self.assertIn(b'folder-indexed-folder-one', response.body)
            self.assertIn(b'>37</span>', response.body)
            self.assertNotIn(b'<table', response.body)
            self.assertNotIn(b'id="folder-dialog-host"', response.body)
            service.return_value.available_source_folders.assert_not_called()
            service.return_value.list_folders.side_effect = WatchedFolderError('Unavailable')
            response = console_ui.storage_source_status(request)
            self.assertNotIn(b'folder-indexed-', response.body)
            self.assertIn(b'storage-connection-status', response.body)

    def test_refresh_replaces_connection_banner_when_agent_is_unavailable(self):
        """
        GIVEN the native storage console scenario where agent is unavailable.
        WHEN console_ui.storage_source_list_response() runs.
        THEN refresh replaces connection banner when agent is unavailable.
        """
        from console.services.indexing_service import IndexingServiceError
        request = Request({'type': 'http', 'method': 'GET', 'path': '/admin/storage-sources/list', 'headers': []})
        with patch.object(console_ui, 'watched_folder_guidance', return_value={'sources': [], 'discovery_error': ''}), patch.object(console_ui, 'indexing_service') as service:
            service.return_value.storage_capabilities.return_value = {'native': True, 'connected': True}
            self.assertIn(b'Native Agent connected', console_ui.storage_source_list_response(request).body)
            service.return_value.storage_capabilities.side_effect = IndexingServiceError('Agent unavailable')
            response = console_ui.storage_source_list_response(request)
            self.assertNotIn(b'Native Agent connected', response.body)
            self.assertIn(b'Agent unavailable', response.body)
            self.assertNotIn(b'every ', response.body)


if __name__ == '__main__':
    unittest.main()
