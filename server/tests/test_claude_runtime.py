# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

from app.services.native_recovery import NativeRecovery
from shared.claude_runtime import publish, read_origin, resolve
from tests.test_native_recovery import state

ORIGIN = 'https://rokorag.example.test'
DEFAULTS = dict(mode='native_single_user', issuer='https://openai.example.test', port=7447,
                claude=dict(mode='disabled', issuer='https://legacy.example.test', port=7448,
                            redirectUri='', tunnelResource=''))


class RuntimeTests(unittest.TestCase):
    def test_saved_row_is_authoritative_and_pending_deleted_disabled_are_closed(self):
        """
        GIVEN the Claude runtime case configured with connection.
        WHEN resolve() runs.
        THEN saved row is authoritative and pending deleted disabled are closed.
        """
        connection = Mock()
        for row, enabled, expected in [(None, True, ''),
                ((uuid4(), 1, True, ''), True, ''),
                ((uuid4(), 1, False, ORIGIN), True, ''),
                ((uuid4(), 1, True, ORIGIN), False, ''),
                ((uuid4(), 1, True, ORIGIN), True, ORIGIN)]:
            with self.subTest(row=row, enabled=enabled):
                connection.execute.return_value.fetchone.return_value = row
                desired, _ = resolve(connection, DEFAULTS, enabled)
                self.assertEqual(desired['issuer'], DEFAULTS['issuer'])
                self.assertEqual(desired['claude']['mode'], 'native_single_user' if expected else 'disabled')
                if expected:
                    self.assertEqual(desired['claude']['issuer'], expected)
        self.assertEqual(DEFAULTS['claude']['issuer'], 'https://legacy.example.test')

    def test_missing_corrupt_expired_and_disabled_snapshots_fail_closed(self):
        """
        GIVEN the Claude runtime fixtures used by this case.
        WHEN read_origin() runs.
        THEN read_origin() equals '' and read_origin() equals ORIGIN.
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'runtime.json'
            self.assertEqual(read_origin(path), '')
            path.write_text('{')
            self.assertEqual(read_origin(path), '')
            desired = dict(DEFAULTS, claude=dict(DEFAULTS['claude'], mode='native_single_user', issuer=ORIGIN))
            publish(path, desired)
            self.assertEqual(read_origin(path), ORIGIN)
            data = json.loads(path.read_text())
            data['expires'] = 0
            path.write_text(json.dumps(data))
            self.assertEqual(read_origin(path), '')
            publish(path)
            self.assertEqual(read_origin(path), '')

    def test_ack_failure_retry_restart_and_configuration_race(self):
        """
        GIVEN the Claude runtime case configured with boot.
        WHEN read_origin() runs.
        THEN read_origin() equals '' and recovery.synchronize() is true.
        """
        boot = uuid4()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'runtime.json'
            connection = MagicMock()
            connection.__enter__.return_value = connection
            row = (uuid4(), 1, True, ORIGIN)
            connection.execute.return_value.fetchone.return_value = row
            recovery = NativeRecovery(DEFAULTS, lambda: connection, path, True)
            with patch('app.services.native_recovery.recovery_status', return_value=state(boot)), \
                    patch('app.services.native_recovery.hydrate_roots'), \
                    patch('app.services.native_recovery.configure_chat') as configure:
                def acknowledge(client, desired):
                    self.assertEqual(read_origin(path), '')
                configure.side_effect = acknowledge
                self.assertTrue(recovery.synchronize(Mock()))
                self.assertEqual(read_origin(path), ORIGIN)
                self.assertFalse(recovery.synchronize(Mock()))
                configure.assert_called_once()
                # Changing origin closes publication before attempting the Native update.
                connection.execute.return_value.fetchone.return_value = (row[0], 2, True, 'https://new.example.test')
                configure.side_effect = OSError('Native offline')
                with self.assertRaises(OSError):
                    recovery.synchronize(Mock())
                self.assertEqual(read_origin(path), '')
                configure.side_effect = acknowledge
                self.assertTrue(recovery.synchronize(Mock()))
                self.assertEqual(read_origin(path), 'https://new.example.test')
                restarted = NativeRecovery(DEFAULTS, lambda: connection, path, True)
                self.assertTrue(restarted.synchronize(Mock()))
                # A row edited during acknowledgement is never published.
                def concurrent_edit(client, desired):
                    connection.execute.return_value.fetchone.return_value = (row[0], 4, True, ORIGIN)
                configure.side_effect = concurrent_edit
                connection.execute.return_value.fetchone.return_value = (row[0], 3, True, 'https://race.example.test')
                with self.assertRaisesRegex(Exception, 'CHANGED_RETRY'):
                    recovery.synchronize(Mock())
                self.assertEqual(read_origin(path), '')

    def test_supervisor_replaces_only_child_on_origin_change_and_stops_on_expiry(self):
        """
        GIVEN the Claude runtime case configured with process.
        WHEN Supervisor() runs.
        THEN supervisor replaces only child on origin change and stops on expiry.
        """
        from mcp_service.claude_supervisor import Supervisor
        process = Mock()
        process.poll.return_value = None
        supervisor = Supervisor()
        with patch('mcp_service.claude_supervisor.read_origin', side_effect=['', ORIGIN, ORIGIN, 'https://new.example.test', '']), \
                patch('mcp_service.claude_supervisor.subprocess.Popen', return_value=process) as spawn, \
                patch('mcp_service.claude_supervisor.urlopen', side_effect=OSError), patch.object(Path, 'touch'):
            supervisor.tick()
            spawn.assert_not_called()
            supervisor.tick()
            self.assertEqual(spawn.call_args.kwargs['env']['ROKORAG_CHAT_RESOURCE'], ORIGIN + '/mcp')
            supervisor.tick()
            self.assertEqual(spawn.call_count, 1)
            supervisor.tick()
            self.assertEqual(spawn.call_count, 2)
            self.assertEqual(spawn.call_args.kwargs['env']['ROKORAG_CHAT_ISSUER'], 'https://new.example.test')
            supervisor.tick()
            self.assertIsNone(supervisor.child)
            self.assertEqual(process.terminate.call_count, 2)

    def test_unacknowledged_backend_oauth_never_reaches_native(self):
        """
        GIVEN the Claude runtime case configured with app.
        WHEN client.post() runs.
        THEN status_code equals 503 and exchange receives no calls.
        """
        from fastapi import FastAPI
        from starlette.testclient import TestClient
        from app.api.routes.chat_oauth import router
        app = FastAPI()
        app.include_router(router)
        with TestClient(app) as client, patch.dict(os.environ, ROKORAG_CLAUDE_RUNTIME_FILE='missing-runtime.json'), \
                patch('app.services.native_storage_service.NativeStorageService._exchange') as exchange:
            for operation in ('metadata', 'register', 'authorize', 'token'):
                self.assertEqual(client.post('/api/v1/chat/claude/oauth/' + operation).status_code, 503)
            exchange.assert_not_called()
