# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import json
import unittest
from unittest.mock import Mock

from app.services.native_configuration import configure_chat
from scripts.deployment import docker_operations as deploy
from shared.chat_configuration import chat_configuration
from shared.native_enrollment import EnrollmentError as PairingError
from tests.test_swarm_deploy import configuration


class ChatDeploymentTests(unittest.TestCase):
    def test_chatgpt_defaults_require_a_finalized_cloudflare_connection(self):
        """
        GIVEN the chat deployment fixtures used by this case.
        WHEN chat_configuration() runs.
        THEN ChatGPT defaults require a finalized cloudflare connection.
        """
        config = configuration()
        desired = chat_configuration(config)
        self.assertEqual(desired['tunnelResource'], '')
        self.assertFalse(desired['publicOAuth'])
        self.assertTrue(desired['issuer'].endswith('.invalid'))

    def test_deployment_derives_same_native_and_mcp_settings(self):
        """
        GIVEN the chat deployment case configured with desired.
        WHEN deploy.render() runs.
        THEN desired['mode'] equals 'native_single_user' and desired['identityMode']
          equals 'native_single_user'.
        """
        config = configuration()
        config['native_agent'] = True
        config['settings']['MCP_ENABLED'] = 'true'
        desired = chat_configuration(config)
        stack, _, _ = deploy.render(config)
        self.assertEqual(desired['mode'], 'native_single_user')
        self.assertEqual(desired['identityMode'], 'native_single_user')
        self.assertEqual(desired['claude']['identityMode'], 'native_single_user')
        self.assertTrue(desired['issuer'].endswith('.invalid'))
        self.assertEqual(stack['services']['mcp']['environment']['ROKORAG_CHAT_ISSUER'], desired['issuer'])
        mcp = stack['services']['mcp']
        self.assertNotIn('ROKORAG_MCP_TUNNEL_URL', mcp['environment'])
        self.assertEqual(mcp['healthcheck']['test'],
            ['CMD', 'python', '-m', 'mcp_service.openai_supervisor', '--health'])
        self.assertEqual(desired, chat_configuration(config))
        self.assertEqual(stack['services']['rokorag']['environment']['MCP_DOCUMENT_AUTHZ_STUB'], 'false')
        config['settings']['MCP_DOCUMENT_AUTHZ_STUB'] = 'true'
        with self.assertRaisesRegex(deploy.DeploymentError, 'Every installation requires Native file authorization'):
            deploy.render(config)

    def test_enterprise_identity_is_explicit_and_disallows_authz_bypass(self):
        """
        GIVEN the chat deployment fixtures used by this case.
        WHEN config['settings'].update() runs.
        THEN enterprise identity is explicit and disallows authz bypass.
        """
        config = configuration()
        config['native_agent'] = True
        config['settings'].update(MCP_ENABLED='true')
        config['settings'].pop('MCP_IDENTITY_MODE')
        with self.assertRaisesRegex(deploy.DeploymentError, 'MCP_IDENTITY_MODE'):
            deploy.validate_config(config)
        config['settings']['MCP_IDENTITY_MODE'] = 'entra'
        desired = chat_configuration(config)
        self.assertEqual(desired['identityMode'], 'entra')
        self.assertEqual(desired['claude']['identityMode'], 'entra')
        config['settings']['MCP_DOCUMENT_AUTHZ_STUB'] = 'true'
        with self.assertRaisesRegex(deploy.DeploymentError, 'MCP_DOCUMENT_AUTHZ_STUB'):
            deploy.validate_config(config)

    def test_initializer_requires_exact_native_readiness(self):
        """
        GIVEN the chat deployment case configured with desired and client.
        WHEN configure_chat() runs.
        THEN initializer requires exact native readiness.
        """
        desired = chat_configuration(configuration())
        client = Mock()
        desired.pop('claude')  # This case checks the backward-compatible OpenAI contract.
        success = desired | {'ready': True, 'localClientId': 'rokorag-api-test'}
        client.exchange.return_value = (200, json.dumps(success))
        configure_chat(client, desired)
        client.exchange.assert_called_once_with('PUT', '/controller/v1/storage-sources/chat/configuration', desired)
        for result in [success | {'ready': False}, success | {'mode':'development'},
                       success | {'publicOAuth': True},
                       {key: value for key, value in success.items() if key != 'publicOAuth'}, {}, []]:
            client.exchange.return_value = (200, json.dumps(result))
            with self.assertRaises(PairingError):
                configure_chat(client, desired)
        public_desired = desired | {'mode': 'native_single_user', 'issuer': 'https://chatgpt.example.com',
                                    'publicOAuth': True}
        public_success = public_desired | {'ready': True, 'localClientId': 'rokorag-api-test'}
        client.exchange.return_value = (200, json.dumps(public_success))
        configure_chat(client, public_desired)
        client.exchange.return_value = (200, json.dumps(public_success | {'publicOAuth': False}))
        with self.assertRaises(PairingError):
            configure_chat(client, public_desired)
        client.exchange.return_value = (404, 'private diagnostic')
        with self.assertRaisesRegex(PairingError, '^CHAT_CONFIGURATION_HTTP_404$'):
            configure_chat(client, desired)
