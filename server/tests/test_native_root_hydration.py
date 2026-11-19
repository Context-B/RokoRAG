# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import json
import unittest
from io import BytesIO
from unittest.mock import Mock, call, patch

from app.services.native_configuration import hydrate_roots
from app.services.native_root_hydration import NativeRootHydrationError, hydrate_native_roots
from app.services.native_storage_service import NativeStorageError, NativeStorageService
from shared.native_enrollment import EnrollmentError as PairingError


class NativeRootHydrationTests(unittest.TestCase):
    def setUp(self):
        self.desired = {'configurationRevision': 7, 'sources': []}
        self.accepted = {'configurationRevision': 7, 'sources': []}

    def test_pushes_snapshot_and_returns_acknowledgement(self):
        """
        GIVEN the native root hydration fixtures used by this case.
        WHEN hydrate_native_roots() runs.
        THEN pushes snapshot and returns acknowledgement.
        """
        for sources in ([], [{'sourceId': 'root', 'revision': 3, 'desiredActive': False}]):
            with self.subTest(sources=sources):
                desired = {**self.desired, 'sources': sources}
                load = Mock(return_value=desired)
                exchange = Mock(return_value=self.accepted)
                self.assertIs(hydrate_native_roots(load, exchange), self.accepted)
                load.assert_called_once_with()
                exchange.assert_called_once_with('PUT', '/configuration', desired, limit=1024 * 1024)

    def test_rejects_invalid_acknowledgements(self):
        """
        GIVEN the native root hydration fixtures used by this case.
        WHEN hydrate_native_roots() runs.
        THEN NativeRootHydrationError is raised.
        """
        for response in (None, [], {}, {'configurationRevision': 6, 'sources': []},
                         {'configurationRevision': 7}, {'configurationRevision': 7, 'sources': {}}):
            with self.subTest(response=response), self.assertRaises(NativeRootHydrationError):
                hydrate_native_roots(lambda: self.desired, Mock(return_value=response))

    def test_snapshot_and_transport_failures_propagate_without_retry(self):
        """
        GIVEN the native root hydration case configured with error and exchange.
        WHEN hydrate_native_roots() runs.
        THEN ConnectionError is raised and result.exception is error.
        """
        error = ConnectionError('unavailable')
        exchange = Mock()
        with self.assertRaises(ConnectionError) as result:
            hydrate_native_roots(Mock(side_effect=error), exchange)
        self.assertIs(result.exception, error)
        exchange.assert_not_called()
        exchange.side_effect = error
        with self.assertRaises(ConnectionError) as result:
            hydrate_native_roots(lambda: self.desired, exchange)
        self.assertIs(result.exception, error)
        exchange.assert_called_once()

    def test_pairing_reads_the_supplied_connection(self):
        """
        GIVEN the native root hydration fixtures used by this case.
        WHEN hydrate_roots() runs.
        THEN hydrate_roots() equals self.accepted and snapshot receives the expected
          call.
        """
        connection, client = Mock(), Mock()
        client.exchange.return_value = (200, json.dumps(self.accepted).encode())
        with patch('app.services.native_configuration.NativeRootConfigurationService.snapshot',
                   return_value=self.desired) as snapshot:
            self.assertEqual(hydrate_roots(connection, client), self.accepted)
        snapshot.assert_called_once_with(connection)
        client.exchange.assert_called_once_with(
            'PUT', '/controller/v1/storage-sources/configuration', self.desired, limit=1024 * 1024)

    def test_pairing_preserves_status_and_response_errors(self):
        """
        GIVEN the native root hydration fixtures used by this case.
        WHEN hydrate_roots() runs.
        THEN pairing preserves status and response errors.
        """
        for status, raw, message in (
            (201, b'{}', 'ROOT_CONFIGURATION_HTTP_201'),
            (503, b'private error', 'ROOT_CONFIGURATION_HTTP_503'),
            (200, b'not json', 'ROOT_CONFIGURATION_RESPONSE_INVALID'),
            (200, b'{"configurationRevision":6,"sources":[]}', 'ROOT_CONFIGURATION_RESPONSE_INVALID'),
        ):
            with self.subTest(status=status, raw=raw), patch(
                'app.services.native_configuration.NativeRootConfigurationService.snapshot', return_value=self.desired
            ):
                client = Mock()
                client.exchange.return_value = status, raw
                with self.assertRaisesRegex(PairingError, message):
                    hydrate_roots(Mock(), client)

    def test_runtime_hydrates_before_storage_operation(self):
        """
        GIVEN the native root hydration fixtures used by this case.
        WHEN service.request() runs.
        THEN service.request() equals {'file': 'result'} and exchange.call_args_list
          equals the expected value.
        """
        service = NativeStorageService()
        with patch('app.dataservices.native_root_configuration_service.NativeRootConfigurationService.get_snapshot',
                   return_value=self.desired), patch.object(service, '_exchange',
                   side_effect=[self.accepted, {'file': 'result'}]) as exchange:
            self.assertEqual(service.request('GET', '/files'), {'file': 'result'})
        self.assertEqual(exchange.call_args_list, [
            call('PUT', '/configuration', self.desired, limit=1024 * 1024),
            call('GET', '/files', None, limit=1024 * 1024),
        ])

    def test_failed_hydration_blocks_download_and_maps_runtime_error(self):
        """
        GIVEN the native root hydration fixtures used by this case.
        WHEN service.download_content() runs.
        THEN failed hydration blocks download and maps runtime error.
        """
        service = NativeStorageService()
        with patch('app.dataservices.native_root_configuration_service.NativeRootConfigurationService.get_snapshot',
                   return_value=self.desired), patch.object(service, '_exchange', return_value={}), \
                patch('app.services.native_storage_service.PairingClient') as transport:
            with self.assertRaisesRegex(NativeStorageError, 'did not accept') as result:
                service.download_content('unused', 'file', 'etag', BytesIO())
        self.assertEqual(result.exception.status, 503)
        transport.assert_not_called()

    def test_runtime_preserves_transport_exception(self):
        """
        GIVEN the native root hydration case configured with error.
        WHEN service.ensure_hydrated() runs.
        THEN runtime preserves transport exception.
        """
        service = NativeStorageService()
        error = NativeStorageError('conflict', 409)
        with patch('app.dataservices.native_root_configuration_service.NativeRootConfigurationService.get_snapshot',
                   return_value=self.desired), patch.object(service, '_exchange', side_effect=error):
            with self.assertRaises(NativeStorageError) as result:
                service.ensure_hydrated()
        self.assertIs(result.exception, error)
