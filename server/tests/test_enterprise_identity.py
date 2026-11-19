# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import os
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from starlette.testclient import TestClient

from app.api.routes.chat_oauth import router
from tests.console_auth_fixtures import verified_api_session


class EnterpriseIdentityTests(unittest.TestCase):
    def setUp(self):
        self.app = FastAPI()
        self.app.include_router(router)

    def test_configuration_forwards_secrets_but_never_reflects_them(self):
        """
        GIVEN a verified session and enterprise identity settings with a client secret.
        WHEN the administrator submits the configuration.
        THEN native identity storage receives the secret and the API returns only public
          settings.
        """
        settings = {'mode': 'entra', 'tenantId': '11111111-1111-1111-1111-111111111111',
                    'clientId': '22222222-2222-2222-2222-222222222222', 'sidCacheMinutes': 30}
        with TestClient(self.app) as client, verified_api_session(client), patch('app.services.native_storage_service.NativeStorageService._exchange') as exchange:
            exchange.return_value = dict(settings, secret='must-not-reflect')
            response = client.post('/api/v1/chat/claude/identity/configure', json={'settings': settings, 'secret': 'synthetic-secret'})
            self.assertEqual(response.status_code, 200)
            self.assertNotIn('secret', response.text)
            self.assertEqual(exchange.call_args.args[1], '/chat/claude/identity/configure')
            self.assertEqual(exchange.call_args.args[2]['secret'], 'synthetic-secret')
            self.assertEqual(response.json()['sidCacheMinutes'], 30)

    def test_enterprise_rejects_document_authorization_bypass(self):
        """
        GIVEN an enterprise identity request while stub document authorization is
          enabled.
        WHEN an administrator attempts configuration.
        THEN the API rejects the request before invoking native storage.
        """
        with TestClient(self.app) as client, verified_api_session(client), patch.dict(os.environ, {'MCP_DOCUMENT_AUTHZ_STUB': 'true'}), \
                patch('app.services.native_storage_service.NativeStorageService._exchange') as exchange:
            response = client.post('/api/v1/chat/claude/identity/configure', json={'settings': {'mode': 'entra'}})
            self.assertEqual(response.status_code, 400)
            exchange.assert_not_called()

    def test_resource_discovery_preserves_native_provider_metadata(self):
        """
        GIVEN the enterprise identity fixtures used by this case.
        WHEN the client sends POST /api/v1/chat/claude/oauth/resource.
        THEN resource discovery preserves native provider metadata.
        """
        expected = {'resource': 'https://rokorag.example/mcp',
                    'authorization_servers': ['https://login.microsoftonline.com/tenant/v2.0']}
        with TestClient(self.app) as client, patch.dict(os.environ, {'ROKORAG_CLAUDE_RUNTIME_FILE': ''}), \
                patch('app.services.native_storage_service.NativeStorageService._exchange') as exchange:
            exchange.return_value = {'status': 200, 'body': expected}
            response = client.post('/api/v1/chat/claude/oauth/resource')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), expected)

    def test_chatgpt_resource_and_shared_identity_use_native(self):
        """
        GIVEN a verified session and native OAuth and identity responses.
        WHEN the client requests ChatGPT resource discovery and shared identity status.
        THEN the routes delegate to their native endpoints and preserve the resource
          metadata.
        """
        expected = {'resource': 'https://rokorag.example/mcp',
                    'authorization_servers': ['https://login.microsoftonline.com/tenant/v2.0'],
                    'scopes_supported': ['api://application/rokorag.search']}
        with TestClient(self.app) as client, verified_api_session(client), patch('app.services.native_storage_service.NativeStorageService._exchange') as exchange:
            exchange.return_value = {'status': 200, 'body': expected}
            response = client.post('/api/v1/chat/oauth/resource')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), expected)
            self.assertEqual(exchange.call_args.args[1], '/chat/oauth')
            exchange.return_value = {'mode': 'entra', 'tenantId': 'tenant', 'clientId': 'application'}
            response = client.post('/api/v1/chat/identity/status')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(exchange.call_args.args[1], '/chat/identity/status')

    def test_bad_ttl_is_rejected_before_native(self):
        """
        GIVEN an identity configuration with a zero SID cache duration.
        WHEN a verified administrator submits it.
        THEN validation returns an unprocessable request before native storage is
          called.
        """
        with TestClient(self.app) as client, verified_api_session(client), patch('app.services.native_storage_service.NativeStorageService._exchange') as exchange:
            response = client.post('/api/v1/chat/claude/identity/configure', json={'settings': {'sidCacheMinutes': 0}})
            self.assertEqual(response.status_code, 422)
            exchange.assert_not_called()

    def test_live_api_cannot_switch_to_single_user(self):
        """
        GIVEN a verified administrator session on a running deployment.
        WHEN the client attempts to select native single-user mode through the live API.
        THEN the API reports that deployment owns the mode and leaves native storage
          untouched.
        """
        with TestClient(self.app) as client, verified_api_session(client), patch('app.services.native_storage_service.NativeStorageService._exchange') as exchange:
            response = client.post('/api/v1/chat/identity/configure',
                                   json={'settings': {'mode': 'native_single_user'}})
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json()['error'], 'identity_mode_is_deployment_owned')
            exchange.assert_not_called()
