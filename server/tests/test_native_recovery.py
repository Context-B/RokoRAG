# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import json
import unittest
from uuid import uuid4
from unittest.mock import MagicMock, Mock, patch

from app.services.native_recovery import NativeRecovery, recovery_status
from shared.native_enrollment import EnrollmentError as PairingError


def state(boot, required=()):
    return {'bootId': str(boot), 'configurationRequired': bool(required),
            'required': list(required), 'hydrated': 'roots' not in required}


class NativeRecoveryTests(unittest.TestCase):
    def test_restart_and_duplicate_notification_use_existing_pushes(self):
        """
        GIVEN the native recovery case configured with connection and recovery.
        WHEN recovery.synchronize() runs.
        THEN recovery.synchronize() is true and recovery.synchronize() is false.
        """
        boot, next_boot = uuid4(), uuid4()
        connection = MagicMock()
        recovery = NativeRecovery({'mode': 'disabled'}, lambda: connection)
        with patch('app.services.native_recovery.recovery_status', side_effect=[
            state(boot, ['roots', 'chat']), state(boot), state(boot),
            state(next_boot, ['roots', 'chat']), state(next_boot),
        ]), patch('app.services.native_recovery.hydrate_roots') as roots, \
                patch('app.services.native_recovery.configure_chat') as chat:
            client = Mock()
            self.assertTrue(recovery.synchronize(client))
            self.assertFalse(recovery.synchronize(client))
            self.assertTrue(recovery.synchronize(client))
        self.assertEqual(roots.call_count, 2)
        roots.assert_called_with(connection.__enter__.return_value, client)
        chat.assert_called_with(client, {'mode': 'disabled'})

    def test_rokorag_restart_reasserts_even_when_native_is_ready(self):
        """
        GIVEN the native recovery scenario where native is ready.
        WHEN NativeRecovery({}, MagicMock()).synchronize() runs.
        THEN rokorag restart reasserts even when native is ready.
        """
        boot = uuid4()
        with patch('app.services.native_recovery.recovery_status', return_value=state(boot)), \
                patch('app.services.native_recovery.hydrate_roots') as roots, \
                patch('app.services.native_recovery.configure_chat'):
            self.assertTrue(NativeRecovery({}, MagicMock()).synchronize(Mock()))
            roots.assert_called_once()

    def test_partial_failure_and_restart_race_are_retried(self):
        """
        GIVEN the native recovery case configured with boot and recovery.
        WHEN recovery.synchronize() runs.
        THEN partial failure and restart race are retried.
        """
        boot = uuid4()
        recovery = NativeRecovery({}, MagicMock())
        with patch('app.services.native_recovery.recovery_status', return_value=state(boot)), \
                patch('app.services.native_recovery.hydrate_roots'), \
                patch('app.services.native_recovery.configure_chat', side_effect=OSError('offline')):
            with self.assertRaises(OSError): recovery.synchronize(Mock())
        self.assertIsNone(recovery.boot_id)
        for after in [state(uuid4()), state(boot, ['gatewayTrust']), state(boot, ['roots'])]:
            with self.subTest(after=after), \
                    patch('app.services.native_recovery.recovery_status', side_effect=[state(boot), after]), \
                    patch('app.services.native_recovery.hydrate_roots'), \
                    patch('app.services.native_recovery.configure_chat'):
                with self.assertRaisesRegex(PairingError, 'NOT_READY'): recovery.synchronize(Mock())
            self.assertIsNone(recovery.boot_id)

    def test_invalid_and_unauthorized_notifications_do_not_trigger_push(self):
        """
        GIVEN the native recovery fixtures used by this case.
        WHEN recovery_status() runs.
        THEN PairingError is raised.
        """
        for status, result in [(401, {}), (404, {}), (200, {}),
                               (200, {**state(uuid4()), 'required': ['unknown']})]:
            with self.subTest(status=status, result=result):
                client = Mock()
                client.exchange.return_value = status, json.dumps(result).encode()
                with self.assertRaises(PairingError): recovery_status(client)

    def test_status_observation_does_not_hydrate(self):
        """
        GIVEN the native recovery fixtures used by this case.
        WHEN service.recovery_status() runs.
        THEN status observation does not hydrate.
        """
        from app.services.native_storage_service import NativeStorageService
        service = NativeStorageService()
        with patch.object(service, '_exchange', return_value=state(uuid4())) as exchange, \
                patch.object(service, 'ensure_hydrated') as hydrate:
            service.recovery_status()
        hydrate.assert_not_called()
        exchange.assert_called_once_with('GET', '/recovery')
