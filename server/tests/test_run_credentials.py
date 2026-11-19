# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

from shared.run_credentials import RunCredentialCache
from shared.provider_credentials import ProviderCredentialError


class RunCredentialCacheTests(unittest.TestCase):
    def setUp(self):
        self.key = ('job', 1, 'credential', 'https://provider.test/v1')
        self.revision = 0
        self.active = True
        self.store = Mock()
        self.store.credential_cache_states.side_effect = lambda keys: {k: self.revision for k in keys} if self.active else {}
        self.credentials = Mock()
        self.credentials.resolve.return_value = 'fixture-secret'
        self.cache = RunCredentialCache(self.store, self.credentials, sweep_seconds=3600)
        self.addCleanup(self.cache.close)

    def test_concurrent_requests_resolve_once(self):
        """
        GIVEN the run credentials fixtures used by this case.
        WHEN entered.wait() runs.
        THEN entered.wait() is true and all() is true.
        """
        entered, release = threading.Event(), threading.Event()
        def resolve(*args):
            entered.set()
            if not release.wait(5):
                raise RuntimeError('test timed out')
            return 'fixture-secret'
        self.credentials.resolve.side_effect = resolve
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(self.cache.get, self.key) for _ in range(8)]
            self.assertTrue(entered.wait(5))
            release.set()
            self.assertTrue(all(f.result(5) == 'fixture-secret' for f in futures))
        self.credentials.resolve.assert_called_once()

    def test_rotation_clears_all_runs_and_reloads(self):
        """
        GIVEN the run credentials case configured with other.
        WHEN self.cache.get() runs.
        THEN rotation clears all runs and reloads.
        """
        other = ('other-job', 1, *self.key[2:])
        self.cache.get(self.key)
        self.cache.get(other)
        copies = [entry.secret for entry in self.cache.entries.values()]
        self.revision += 1
        self.cache.prune()
        self.assertFalse(self.cache.entries)
        self.assertTrue(all(not any(copy) for copy in copies))
        self.credentials.resolve.return_value = 'replacement'
        self.assertEqual(self.cache.get(self.key), 'replacement')

    def test_inactive_run_or_pending_rotation_blocks_cache(self):
        """
        GIVEN the run credentials fixtures used by this case.
        WHEN self.cache.get() runs.
        THEN inactive run or pending rotation blocks cache.
        """
        self.cache.get(self.key)
        self.active = False
        with self.assertRaises(ProviderCredentialError):
            self.cache.get(self.key)
        self.assertFalse(self.cache.entries)

    def test_rotation_during_lookup_cannot_cache_old_key(self):
        """
        GIVEN the run credentials fixtures used by this case.
        WHEN self.cache.get() runs.
        THEN rotation during lookup cannot cache old key.
        """
        def resolve(*args):
            self.revision += 1
            return 'old-secret'
        self.credentials.resolve.side_effect = resolve
        with self.assertRaises(ProviderCredentialError):
            self.cache.get(self.key)
        self.assertFalse(self.cache.entries)

    def test_expiry_capacity_and_shutdown_zero_copies(self):
        """
        GIVEN the run credentials case configured with copy.
        WHEN any() runs.
        THEN expiry capacity and shutdown zero copies.
        """
        self.cache.get(self.key)
        copy = self.cache.entries[self.key].secret
        self.cache.entries[self.key].used -= 1801
        self.cache.prune()
        self.assertFalse(any(copy))
        self.cache.capacity = 1
        self.cache.get(self.key)
        copy = self.cache.entries[self.key].secret
        other = ('other-job', 1, *self.key[2:])
        self.cache.get(other)
        self.assertFalse(any(copy))
        copy = self.cache.entries[other].secret
        self.cache.close()
        self.assertFalse(any(copy))

    def test_database_outage_cannot_use_cached_key(self):
        """
        GIVEN the run credentials fixtures used by this case.
        WHEN self.cache.get() runs.
        THEN database outage cannot use cached key.
        """
        self.cache.get(self.key)
        failure = RuntimeError('database unavailable')
        self.store.credential_cache_states.side_effect = failure
        with self.assertLogs('shared.run_credentials', level='ERROR') as logs, \
                self.assertRaises(ProviderCredentialError) as raised:
            self.cache.get(self.key)
        self.assertIs(raised.exception.__cause__, failure)
        self.assertIn('RuntimeError', '\n'.join(logs.output))
        self.assertNotIn('database unavailable', '\n'.join(logs.output))
        self.assertFalse(self.cache.entries)

    def test_failed_lookup_can_be_retried(self):
        """
        GIVEN the run credentials fixtures used by this case.
        WHEN self.cache.get() runs.
        THEN ProviderCredentialError is raised and self.cache.entries is false.
        """
        self.credentials.resolve.side_effect = ProviderCredentialError('Native unavailable')
        with self.assertRaises(ProviderCredentialError):
            self.cache.get(self.key)
        self.assertFalse(self.cache.entries)
        self.credentials.resolve.side_effect = None
        self.assertEqual(self.cache.get(self.key), 'fixture-secret')

    def test_independent_replica_observes_key_replacement(self):
        """
        GIVEN the run credentials case configured with other.
        WHEN self.cache.get() runs.
        THEN self.cache.get() equals 'replacement' and other.get() equals 'replacement'.
        """
        other = RunCredentialCache(self.store, self.credentials, sweep_seconds=3600)
        self.addCleanup(other.close)
        self.cache.get(self.key)
        other.get(self.key)
        self.revision += 1
        self.credentials.resolve.return_value = 'replacement'
        self.assertEqual(self.cache.get(self.key), 'replacement')
        self.assertEqual(other.get(self.key), 'replacement')

    def test_cached_run_survives_native_outage_but_new_run_does_not(self):
        """
        GIVEN the run credentials fixtures used by this case.
        WHEN self.cache.get() runs.
        THEN cached run survives native outage but new run does not.
        """
        self.cache.get(self.key)
        self.credentials.resolve.side_effect = ProviderCredentialError('Native unavailable')
        self.assertEqual(self.cache.get(self.key), 'fixture-secret')
        with self.assertRaises(ProviderCredentialError):
            self.cache.get(('other-job', 1, *self.key[2:]))
