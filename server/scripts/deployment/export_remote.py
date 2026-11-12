"""Bounded subprocess supervisor; retain live blocked workers across requests."""
import json
import os
import subprocess
import sys
import threading

from scripts.deployment.export_storage import ExportError


class Remote:
    def __init__(self, store):
        self.store = store
        self.lock = threading.Lock()
        self.process = None

    def running(self):
        prior = self.store.get('remote_worker')
        if not prior:
            return False
        if self.process is not None:
            alive = self.process.poll() is None
        else:
            try:
                os.kill(prior['pid'], 0)
                alive = True
            except ProcessLookupError:
                alive = False
        if not alive:
            self.store.put('remote_worker', None)
        return alive

    def call(self, payload, timeout=30):
        if not self.lock.acquire(blocking=False):
            raise ExportError('Export storage operation is already in progress.')
        try:
            prior = self.store.get('remote_worker')
            if prior:
                if self.process is not None:
                    alive = self.process.poll() is None
                else:
                    try:
                        os.kill(prior['pid'], 0)
                        alive = True
                    except ProcessLookupError:
                        alive = False
                if alive:
                    raise ExportError('A previous export filesystem operation is blocked; no overlapping transfer will start.')
                self.store.put('remote_worker', None)
            self.process = subprocess.Popen([sys.executable, '-m', 'scripts.deployment.export_delivery'],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            self.store.put('remote_worker', {'pid': self.process.pid})
            try:
                output, _ = self.process.communicate(json.dumps(payload), timeout=timeout)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                try:
                    self.process.communicate(timeout=1)
                except subprocess.TimeoutExpired:
                    pass  # Kernel filesystem I/O may be uninterruptible.
                raise ExportError('Export storage operation timed out; local package retained for retry.') from None
            self.store.put('remote_worker', None)
            if self.process.returncode:
                raise ExportError('Export storage worker exited unsuccessfully.')
            result = json.loads(output)
            if result.get('error'):
                raise ExportError(result['error'])
            return result
        finally:
            self.lock.release()
