# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import json
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from scripts import installer


class StoragePreflightTests(unittest.TestCase):
    def run_check(self, sources):
        with patch.object(installer, 'storage_access_token', return_value='a' * 64), \
                patch.object(installer, '_read_native_management', return_value=json.dumps(sources).encode()) as read:
            message = installer.check_native_storage('https://localhost:7443', object(), Path('agent.exe'), 'development-process')
        read.assert_called_once()
        self.assertEqual(read.call_args.args[1], '/management/api/v1/storage-sources')
        self.assertEqual(read.call_args.kwargs.get('method', 'GET'), 'GET')
        self.assertEqual(read.call_args.kwargs['access_token'], 'a' * 64)
        return message

    def test_no_sources_is_valid_initial_installation(self):
        """
        GIVEN the storage preflight fixtures used by this case.
        WHEN self.run_check() runs.
        THEN no sources is valid initial installation.
        """
        message = self.run_check([])
        self.assertIn('Native storage API: available.', message)
        self.assertIn('No sources configured', message)
        self.assertIn('RokoRAG console after installation', message)

    def test_existing_failed_or_pending_sources_do_not_block_or_trigger_probes(self):
        """
        GIVEN the storage preflight case configured with sources.
        WHEN self.run_check() runs.
        THEN '3 source(s) configured' appears in self.run_check().
        """
        sources = [{'sourceId': str(uuid4()), 'revision': 1, 'lifecycle': state,
                    'activationReasonCode': 'ACCESS_DENIED', 'status': None}
                   for state in ['Failed', 'Pending', 'Inactive']]
        self.assertIn('3 source(s) configured', self.run_check(sources))

    def test_invalid_metadata_still_blocks(self):
        """
        GIVEN the storage preflight fixtures used by this case.
        WHEN str() runs.
        THEN invalid metadata still blocks.
        """
        for sources in [{}, [{'revision': 1}], [{'sourceId': str(uuid4()), 'revision': 0}]]:
            with self.subTest(sources=sources), self.assertRaises(ValueError):
                self.run_check(sources)

    def test_duplicate_source_ids_still_block(self):
        """
        GIVEN the storage preflight fixtures used by this case.
        WHEN str() runs.
        THEN the assertions verify duplicate source IDs still block.
        """
        source = {'sourceId': str(uuid4()), 'revision': 1}
        with self.assertRaisesRegex(ValueError, 'duplicate IDs'):
            self.run_check([source, source])

    def test_unavailable_api_still_blocks(self):
        """
        GIVEN the storage preflight fixtures used by this case.
        WHEN installer.check_native_storage() runs.
        THEN unavailable API still blocks.
        """
        with patch.object(installer, 'storage_access_token', return_value='a' * 64), \
                patch.object(installer, '_read_native_management', side_effect=ValueError('Cannot reach storage API')):
            with self.assertRaisesRegex(ValueError, 'Cannot reach storage API'):
                installer.check_native_storage('https://localhost:7443', object(), Path('agent.exe'), 'development-process')
