# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import os
import io
import base64
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.console_auth_fixtures import add_audit_context
from starlette.responses import PlainTextResponse
from shared.chat_clients import ChatClientStore
from shared.model_sources import ModelSourceError
from mcp_service.manager import Manager
from console import chat_clients as ui


class ChatApprovalTests(unittest.TestCase):
    def test_console_reports_authorization_and_success(self):
        """
        GIVEN the chat clients case configured with app.
        WHEN the client sends POST /admin/chat-clients/approve.
        THEN console reports authorization and success.
        """
        app = FastAPI()
        app.include_router(ui.router)
        @app.middleware('http')
        async def principal(request, call_next):
            request.state.principal = None
            return await call_next(request)
        with TestClient(app) as client, patch.object(ui, '_post_approval') as post, \
                patch.object(ui, 'approval_result', side_effect=lambda request, **kw: PlainTextResponse(str(kw))) as result:
            code = 'A'*32
            client.post('/admin/chat-clients/approve', data={'code': code})
            post.assert_not_called()
            post.return_value = (403, {'error': 'forbidden'})
            response = client.post('/admin/chat-clients/approve', data={'code': code, 'confirm': 'yes'})
            self.assertEqual(response.status_code, 200)
            self.assertIn('signed-in RokoRAG administrator', response.text)
            post.return_value = (200, {'approved': True})
            response = client.post('/admin/chat-clients/approve', data={'code': code, 'confirm': 'yes'},
                headers={'x-csrf-token': 'csrf'}, cookies={'rokorag_console_session': 'session'})
            self.assertIn('Access approved. Return to the authorization page and select Continue after approval.', response.text)
            self.assertEqual(post.call_args.args[1], code)
            self.assertEqual(post.call_args.args[2]['X-RokoRAG-Console-CSRF'], 'csrf')


def row():
    return dict(id=uuid4(),name='Test',tunnel_id=str(uuid4()),credential_id=uuid4(),
        credential_endpoint='https://api.cloudflare.com',provider='openai',public_origin='',enabled=True,revision=1,
        credential_revision=0,credential_updating=False,test_requested=0,test_completed=0)


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.store=Mock(); self.credentials=Mock(); self.manager=Manager(self.store,self.credentials)
        self.item=row(); self.store.clients.return_value=[self.item]
        self.touch=patch.object(Path,'touch'); self.touch.start(); self.addCleanup(self.touch.stop)

    def attach(self, testing=False):
        process=Mock();process.poll.return_value=None
        self.manager.children[self.item['id']]=dict(process=process,fingerprint=(1,0,0),port=1234,started=0,testing=testing)
        return process

    def test_key_rotation_stops_old_process_before_starting_new(self):
        """
        GIVEN the chat clients case configured with process.
        WHEN self.manager.tick() runs.
        THEN key rotation stops old process before starting new.
        """
        process=self.attach(); self.item['credential_revision']=1
        with patch.object(self.manager,'start') as start:
            self.manager.tick()
        process.terminate.assert_called_once(); process.wait.assert_called_once()
        start.assert_called_once()

    def test_uncertain_key_update_stops_without_resolving(self):
        """
        GIVEN the chat clients case configured with process.
        WHEN self.manager.tick() runs.
        THEN uncertain key update stops without resolving.
        """
        process=self.attach(); self.item['credential_updating']=True
        self.manager.tick()
        process.terminate.assert_called_once(); self.credentials.resolve.assert_not_called()
        self.assertEqual(self.store.report.call_args.args[1],'failed')

    def test_disable_and_delete_stop_child(self):
        """
        GIVEN the chat clients fixtures used by this case.
        WHEN self.attach() runs.
        THEN process.terminate receives the expected call.
        """
        process=self.attach(); self.item['enabled']=False; self.manager.tick()
        process.terminate.assert_called_once()
        process=self.attach();self.store.clients.return_value=[];self.manager.tick()
        process.terminate.assert_called_once()

    def test_crash_backs_off_and_manual_reconnect_bypasses_delay(self):
        """
        GIVEN the chat clients fixtures used by this case.
        WHEN self.attach() runs.
        THEN 'exited with code 1' appears in '/n'.join() and start receives no calls.
        """
        process=self.attach();process.poll.return_value=1
        with self.assertLogs('mcp_service.manager', level='ERROR') as logs:
            self.manager.tick()
        self.assertIn('exited with code 1', '\n'.join(logs.output))
        with patch.object(self.manager,'start') as start:
            self.manager.tick();start.assert_not_called()
            self.item['revision']=2;self.manager.tick();start.assert_called_once()

    def test_start_failure_is_logged_without_entering_reported_detail(self):
        """
        GIVEN the chat clients fixtures used by this case.
        WHEN str() runs.
        THEN start failure is logged without entering reported detail.
        """
        with patch.object(self.manager, 'start', side_effect=RuntimeError('diagnostic cause')), \
                self.assertLogs('mcp_service.manager', level='ERROR') as logs:
            self.manager.tick()
        self.assertIn('diagnostic cause', '\n'.join(logs.output))
        self.assertNotIn('diagnostic cause', str(self.store.report.call_args))

    def test_ready_is_required_before_reporting_connected(self):
        """
        GIVEN the chat clients fixtures used by this case.
        WHEN self.manager.tick() runs.
        THEN ready is required before reporting connected.
        """
        self.attach()
        with patch('mcp_service.manager.urlopen',side_effect=OSError):
            self.manager.tick()
        self.assertEqual(self.store.report.call_args.args[1],'connecting')
        with patch('mcp_service.manager.urlopen') as request:
            request.return_value.__enter__.return_value.status=200;self.manager.tick()
        self.assertEqual(self.store.report.call_args.args[1],'connected')

    def test_secret_is_child_environment_only_and_not_in_logs_or_arguments(self):
        """
        GIVEN the chat clients case configured with secret.
        WHEN self.manager.start() runs.
        THEN secret is child environment only and not in logs or arguments.
        """
        secret = base64.b64encode(json.dumps({'t': self.item['tunnel_id']}).encode()).decode()
        self.credentials.resolve.return_value=secret
        with patch('mcp_service.manager.shutil.which',return_value='cloudflared'), \
             patch('mcp_service.manager.subprocess.Popen') as popen:
            captured={}
            def spawn(command,**kwargs):
                captured.update(command=command,environment=dict(kwargs['env']))
                return Mock(stdout=io.BytesIO(b''))
            popen.side_effect=spawn
            with patch.dict(os.environ,{'DATABASE_URL':'private-db-secret'}):
                self.manager.start(self.item,(1,0,0),False)
        self.assertNotIn(secret,str(captured['command']))
        self.assertEqual(captured['environment']['TUNNEL_TOKEN'],secret)
        self.assertNotIn('DATABASE_URL',captured['environment'])

    def test_diagnostics_are_not_a_chatgpt_test(self):
        """
        GIVEN the chat clients case configured with process.
        WHEN self.manager.tick() runs.
        THEN diagnostics are not a ChatGPT test.
        """
        process=self.attach(testing=True);process.poll.return_value=0
        self.manager.tick()
        self.assertIn('chat search is not verified',self.store.report.call_args.kwargs['test_result'])


class ConsoleTests(unittest.TestCase):
    def test_identity_secrets_trim_only_outer_whitespace(self):
        """
        GIVEN the chat clients case configured with pem.
        WHEN the client sends POST /admin/chat-clients/identity.
        THEN payload['secret'] equals pem and payload['managedSecret'] equals
          'client-secret'.
        """
        pem = '-----BEGIN PRIVATE KEY-----\nbody\n-----END PRIVATE KEY-----'
        with patch.object(ui, '_post_chat', return_value=(200, {'mode': 'okta'})) as post:
            self.client.post('/admin/chat-clients/identity', data={
                'mode': 'okta', 'secret': ' \r\n' + pem + '\r\n ', 'managedSecret': '\tclient-secret\n'})
        payload = post.call_args.args[1]
        self.assertEqual(payload['secret'], pem)
        self.assertEqual(payload['managedSecret'], 'client-secret')

    def test_list_has_add_and_no_global_approval_form(self):
        """
        GIVEN the chat clients fixtures used by this case.
        WHEN the client sends GET /admin/chat-clients.
        THEN list has add and no global approval form.
        """
        text = self.client.get('/admin/chat-clients').text
        self.assertIn('+ Add chat client', text)
        self.assertNotIn('name="code"', text)
        self.assertNotIn('Revoke access', text)

    def test_picker_excludes_existing_provider_and_direct_creation_is_blocked(self):
        """
        GIVEN the chat clients case configured with item and text.
        WHEN the client sends POST /admin/chat-clients.
        THEN picker excludes existing provider and direct creation is blocked.
        """
        item = row(); item['provider'] = 'openai'
        self.store.clients.return_value = [item]
        text = self.client.get('/admin/chat-clients/new').text
        self.assertNotIn('Resume ChatGPT', text)
        self.assertIn('value=""', text)
        self.assertIn('value="claude"', text)
        self.assertIn('already configured', self.client.get('/admin/chat-clients/new?provider=openai').text)
        with patch.object(ui, 'ProviderCredentialClient') as native:
            response = self.client.post('/admin/chat-clients', data=dict(provider='openai', name='Second',
                tunnel_id=str(uuid4()), credential='new', api_key='private'))
        self.assertIn('already configured', response.text)
        native.assert_not_called()
        self.store.save_client.assert_not_called()

    def test_both_remote_types_still_allow_local_add(self):
        """
        GIVEN the chat clients fixtures used by this case.
        WHEN the client sends GET /admin/chat-clients.
        THEN 'href="/admin/chat-clients/new"' appears in text and 'Configure direct
          HTTPS access' is absent from text.
        """
        self.store.clients.return_value = [dict(row(), provider=p) for p in ('openai', 'claude')]
        text = self.client.get('/admin/chat-clients').text
        self.assertIn('href="/admin/chat-clients/new"', text)
        self.assertNotIn('Configure direct HTTPS access', text)
        picker = self.client.get('/admin/chat-clients/new').text
        self.assertIn('ChatGPT Desktop App (Windows)', picker)
        self.assertIn('data-chatgpt-remote="true"', picker)

    def test_chatgpt_local_picker_route_is_available_with_existing_remote(self):
        """
        GIVEN chat clients with existing remote.
        WHEN the client sends GET
          /admin/chat-clients/new?provider=openai&method=local&name=Office.
        THEN ChatGPT local picker route is available with existing remote.
        """
        item = row(); item['provider'] = 'openai'
        self.store.clients.return_value = [item]
        response = self.client.get('/admin/chat-clients/new?provider=openai&method=local&name=Office', follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers['location'], '/admin/chat-clients/local-chatgpt?name=Office')

    def test_authorization_is_provider_specific_and_status_does_not_replace_inputs(self):
        """
        GIVEN the chat clients fixtures used by this case.
        WHEN the client sends POST /admin/chat-clients/approve.
        THEN authorization is provider specific and status does not replace inputs.
        """
        for provider in ('openai', 'claude'):
            item = dict(row(), provider=provider, public_origin='https://rokorag.example.test', runtime_ready=True, manager_current=True, state='connected')
            self.store.get.return_value = item
            text = self.client.get(f'/admin/chat-clients/{item["id"]}/edit?step=authorize').text
            self.assertIn('Connect or verify ChatGPT' if provider == 'openai' else 'Connect or verify Claude', text)
            self.assertNotIn('name="code"', text)
            self.assertIn('Personal approval authority', text)
            self.assertNotIn('<select name="provider"', text)
            self.assertIn('id="claude-wizard"', text)
            self.assertNotIn('hx-get="/admin/chat-clients/status"', text)
            partial = self.client.get(f'/admin/chat-clients/{item["id"]}/connection-status')
            self.assertNotIn('name="code"', partial.text)
            self.assertEqual(partial.headers['cache-control'], 'no-store')
            with patch.object(ui, '_post_approval', return_value=(200, {'approved': True})) as approve:
                response = self.client.post('/admin/chat-clients/approve', data=dict(
                    client_id=str(item['id']), provider='wrong', code='A'*32, confirm='yes'))
                self.assertIn('Access approved. Return to the authorization page and select Continue after approval.', response.text)
                self.assertEqual(approve.call_args.args[-1], provider)

    def test_wizard_contains_revocation_and_guided_test(self):
        """
        GIVEN the chat clients case configured with item.
        WHEN self.client.get() runs.
        THEN 'Revoke ChatGPT access' appears in text and 'Test search and document
          links' appears in text.
        """
        item = dict(row(), provider='openai')
        self.store.get.return_value = item
        text = self.client.get(f'/admin/chat-clients/{item["id"]}/edit?step=connection').text
        self.assertIn('Revoke ChatGPT access', text)
        text = self.client.get(f'/admin/chat-clients/{item["id"]}/edit?step=test').text
        self.assertIn('Test search and document links', text)

    def setUp(self):
        app=FastAPI(); add_audit_context(app); app.include_router(ui.router); self.client=TestClient(app)
        self.store=Mock();self.store.clients.return_value=[];self.store.list_sources.return_value=[]
        self.store.validate.side_effect=ChatClientStore.validate
        self.patch=patch.object(ui,'ChatClientStore',return_value=self.store);self.patch.start();self.addCleanup(self.patch.stop)
        self.store.get.return_value = row()
        self.store.get_setup.return_value = dict(revision=1, phase='authorize', status='verified', events={})
        wizard_patch = patch('console.chat_wizard.SetupStore', return_value=self.store)
        wizard_patch.start(); self.addCleanup(wizard_patch.stop)
        login_patch = patch('console.chat_wizard.remote_login_status', return_value={'ready': True, 'message': '', 'url': 'https://rokorag.example.test/identity'})
        login_patch.start(); self.addCleanup(login_patch.stop)
        local_patch = patch.object(ui, 'local_setup_summary', return_value={})
        local_patch.start(); self.addCleanup(local_patch.stop)

    def test_new_key_is_forwarded_not_rendered_or_saved_in_database(self):
        """
        GIVEN a new Cloudflare key submitted with the connection form.
        WHEN the route saves the connection.
        THEN native storage receives the key and the response and persisted connection
          omit it.
        """
        with patch.object(ui,'ProviderCredentialClient') as native:
            self.store.credential_update.return_value.__enter__=Mock()
            self.store.credential_update.return_value.__exit__=Mock(return_value=False)
            response=self.client.post('/admin/chat-clients',data=dict(name='Demo',tunnel_id=str(uuid4()),credential='new',api_key='fixture-key'))
        self.assertEqual(response.status_code,200)
        self.assertNotIn('fixture-key',response.text)
        native.return_value.store.assert_called_once()
        self.assertNotIn('fixture-key',str(self.store.save_client.call_args))

    def test_unlisted_credential_cannot_be_selected(self):
        """
        GIVEN a submitted credential that is absent from the available list.
        WHEN the connection form is saved.
        THEN the route neither saves the connection nor opens native credential storage.
        """
        with patch.object(ui,'ProviderCredentialClient') as native:
            response=self.client.post('/admin/chat-clients',data=dict(name='Demo',tunnel_id=str(uuid4()),credential=str(uuid4())+'|https://api.openai.com',api_key='fixture-key'))
        native.assert_not_called();self.store.save_client.assert_not_called()
        self.assertNotIn('fixture-key',response.text)

    def test_pasted_credentials_trim_surrounding_whitespace_for_both_providers(self):
        """
        GIVEN pasted tunnel keys with leading and trailing whitespace.
        WHEN Claude and ChatGPT connections are saved.
        THEN native storage receives the trimmed key and the response leaves it out.
        """
        for provider in ('openai', 'claude'):
            with self.subTest(provider=provider), patch.object(ui, 'ProviderCredentialClient') as native:
                self.store.credential_update.return_value.__enter__ = Mock()
                self.store.credential_update.return_value.__exit__ = Mock(return_value=False)
                response = self.client.post('/admin/chat-clients', data=dict(
                    provider=provider, name='Demo', tunnel_id=str(uuid4()),
                    credential='new', api_key=' \t\r\nfixture-key\u00a0 '))
                native.return_value.store.assert_called_once()
                self.assertEqual(native.return_value.store.call_args.args[2], 'fixture-key')
                self.assertNotIn('fixture-key', response.text)

    def test_internal_whitespace_credentials_are_not_stored(self):
        """
        GIVEN tunnel keys with whitespace inside the token.
        WHEN the administrator submits them.
        THEN the route reports a validation error and leaves native storage untouched.
        """
        for provider in ('openai', 'claude'):
            with self.subTest(provider=provider), patch.object(ui, 'ProviderCredentialClient') as native:
                response = self.client.post('/admin/chat-clients', data=dict(
                    provider=provider, name='Demo', tunnel_id=str(uuid4()),
                    credential='new', api_key=' fixture key '))
                native.return_value.store.assert_not_called()
                self.assertIn('must contain no whitespace', response.text)

    def test_existing_tunnel_token_reused_without_reading_secret(self):
        """
        GIVEN an existing tunnel credential for the selected connection.
        WHEN the connection is saved again.
        THEN the route reuses the credential reference without looking up or rewriting
          the secret.
        """
        saved = row()
        self.store.get.return_value = saved
        with patch.object(ui,'ProviderCredentialClient') as native:
            native.return_value.call.return_value.available=True
            self.client.post('/admin/chat-clients',data=dict(id=str(saved['id']), provider='openai', name='Demo',
                tunnel_id=saved['tunnel_id'],credential=str(saved['credential_id'])+'|https://api.cloudflare.com'))
        native.return_value.resolve.assert_not_called();native.return_value.store.assert_not_called()
        self.store.save_client.assert_called_once()

    def test_official_endpoint_only(self):
        """
        GIVEN a credential configuration that points at an unsupported endpoint.
        WHEN the connection store validates it.
        THEN validation refuses the configuration before it can be saved.
        """
        data=row();data['credential_endpoint']='https://attacker.invalid'
        with self.assertRaises(ModelSourceError):ChatClientStore.validate(data)
