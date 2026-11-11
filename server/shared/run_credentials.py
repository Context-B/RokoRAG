# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Process-local secrets for active sync runs; no persistent secret cache."""
import logging
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass, field

from shared.provider_credentials import ProviderCredentialError


logger = logging.getLogger(__name__)


@dataclass(repr=False)
class Entry:
    revision: int
    secret: bytearray = field(repr=False)
    used: float

    def clear(self):
        self.secret[:] = b'\0' * len(self.secret)


class RunCredentialCache:
    def __init__(self, store, credentials, *, idle_seconds=1800, capacity=256, sweep_seconds=1):
        self.store, self.credentials = store, credentials
        self.idle_seconds, self.capacity = idle_seconds, capacity
        self.sweep_seconds = sweep_seconds
        self.entries, self.pending = {}, {}
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.thread = None

    def _remove(self, key):
        entry = self.entries.pop(key, None)
        if entry:
            entry.clear()

    def get(self, key):
        # Never use cached keys if epoch/run validation is unavailable.
        try:
            revision = self.store.credential_cache_states([key]).get(key)
        except Exception as error:
            with self.lock:
                self._remove(key)
            logger.error(
                'Credential cache validation failed: %s sqlstate=%s',
                type(error).__name__,
                getattr(error, 'sqlstate', None),
            )
            raise ProviderCredentialError('Unable to validate the sync run and credential cache.') from error
        if revision is None:
            with self.lock:
                self._remove(key)
            raise ProviderCredentialError('Sync run is inactive or provider key replacement is pending. Resume the run or retry the key replacement.')
        with self.lock:
            if self.stop.is_set():
                raise ProviderCredentialError('Credential cache is closed.')
            if self.thread is None:
                self.thread = threading.Thread(target=self._sweep, name='rokorag-credential-expiry', daemon=True)
                self.thread.start()
            entry = self.entries.get(key)
            if entry and entry.revision == revision and time.monotonic() - entry.used < self.idle_seconds:
                entry.used = time.monotonic()
                return entry.secret.decode('utf-8')
            self._remove(key)
            flight = (key, revision)
            future = self.pending.get(flight)
            owner = future is None
            if owner:
                future = self.pending[flight] = Future()
        if not owner:
            if not future.result():  # Futures signal completion only; never hold a secret.
                raise ProviderCredentialError('Concurrent provider credential lookup failed. Retry the request.')
            return self.get(key)
        secret = None
        try:
            secret = bytearray(self.credentials.resolve(key[2], key[3]).encode('utf-8'))
            if self.store.credential_cache_states([key]).get(key) != revision:
                raise ProviderCredentialError('Provider credential or sync run changed during lookup. Retry the request.')
            with self.lock:
                if self.stop.is_set():
                    raise ProviderCredentialError('Credential cache is closed.')
                while len(self.entries) >= self.capacity:
                    self._remove(min(self.entries, key=lambda k: self.entries[k].used))
                self._remove(key)
                self.entries[key] = Entry(revision, secret, time.monotonic())
                result = secret.decode('utf-8')
                secret = None
                future.set_result(True)
                return result
        except Exception:
            # Do not retain exception tracebacks containing a resolved key in a Future.
            future.set_result(False)
            raise
        finally:
            if secret is not None:
                secret[:] = b'\0' * len(secret)
            with self.lock:
                self.pending.pop(flight, None)

    def prune(self):
        with self.lock:
            keys = list(self.entries)
        try:
            states = self.store.credential_cache_states(keys)
        except Exception as error:
            logger.error(
                'Credential cache pruning failed closed: %s sqlstate=%s',
                type(error).__name__,
                getattr(error, 'sqlstate', None),
            )
            states = {}  # Fail closed and drop copies if the database is unavailable.
        with self.lock:
            for key in keys:
                entry = self.entries.get(key)
                if entry and (states.get(key) != entry.revision or time.monotonic()-entry.used >= self.idle_seconds):
                    self._remove(key)

    def _sweep(self):
        while not self.stop.wait(self.sweep_seconds):
            self.prune()

    def close(self):
        self.stop.set()
        with self.lock:
            for key in list(self.entries):
                self._remove(key)
