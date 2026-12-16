"""Supervise wizard downloads in FastEmbed's single service process.

Downloads exposes start, status and stop. Each child writes only to a private
staging directory. Publication, cancellation and other cache mutations for a
model are serialized so only verified files become visible to inference.
"""
from contextlib import contextmanager
import json
from pathlib import Path
import shutil
import subprocess
import sys
from threading import Lock, Thread
from time import monotonic

from shared.fastembed_cache import model_cache_directory, model_ready_marker


class Downloads:
    """Track one cancellable process per catalog model and expose JSON progress snapshots."""

    def __init__(self, manager):
        self.manager = manager
        self.lock = Lock()
        self.jobs = {}
        self.external = set()

    @contextmanager
    def cache_operation(self, name):
        """Reserve a model for an existing synchronous download or delete request."""
        with self.lock:
            if name in self.external or self.jobs.get(name, {}).get('active'):
                raise ValueError('Another model operation is in progress.')
            self.external.add(name)
        try:
            yield
        finally:
            with self.lock:
                self.external.remove(name)

    def start(self, name):
        """Start or join a transfer by model name without resetting elapsed time on a rejoin."""
        with self.lock:
            if name in self.external:
                raise ValueError('Another model operation is in progress.')
            if self.manager.get_model(name).downloaded or self.jobs.get(name, {}).get('active'):
                return
            directory = model_cache_directory(self.manager.cache_root, name)
            stage = directory.with_name(directory.name + '.downloading')
            job = dict(state='waiting', active=True, process=None, stage=stage, started=monotonic())
            self.jobs[name] = job
            Thread(target=self._run, args=(name, directory, job), daemon=True).start()

    def _run(self, name, directory, job):
        """Reap the child before deleting partial files or publishing its verified cache."""
        stage = job['stage']
        state, error = 'failed', ''
        try:
            if stage.exists():
                shutil.rmtree(stage)
            stage.mkdir(parents=True)
            with self.lock:
                if job['state'] == 'stopping':
                    return
                process = subprocess.Popen([sys.executable, '-m', 'fastembed_service.download_worker', str(stage), name])
                job['process'] = process
            code = process.wait()
            with self.lock:
                if job['state'] == 'stopping':
                    return
                if code or not model_ready_marker(stage, name).is_file():
                    failure = stage / 'error.txt'
                    raise ValueError(failure.read_text() if failure.exists() else 'The model download was interrupted.')
                if directory.exists():
                    shutil.rmtree(directory)
                model_cache_directory(stage, name).rename(directory)
                self.manager.preparation.cache_clear()
                self.manager._load_model.cache_clear()
                state = 'complete'
        except Exception as exc:
            error = str(exc)
        finally:
            try:
                if stage.exists():
                    shutil.rmtree(stage)
            except OSError as exc:
                error = f'Could not clean up the incomplete download: {exc}'
            with self.lock:
                if job['state'] == 'stopping' and state != 'complete' and not error:
                    state = 'stopped'
                job.update(active=False, process=None, state=state, error=error)

    def stop(self, name):
        """Request cancellation; stopping remains visible until all writes and cleanup finish."""
        with self.lock:
            job = self.jobs.get(name)
            if job and job['active']:
                job['state'] = 'stopping'
                process = job['process']
                if process and process.poll() is None:
                    process.kill()

    def status(self, name):
        """Return a model's state, optional byte counts, active elapsed seconds or terminal error."""
        with self.lock:
            job = self.jobs.get(name)
            if not job or not job['active']:
                if self.manager.get_model(name).downloaded:
                    return {'state': 'complete'}
                return {'state': job['state'] if job and job['state'] != 'complete' else 'stopped',
                        'error': job.get('error', '') if job else ''}
            if job['state'] == 'stopping':
                return {'state': 'stopping'}
            try:
                snapshot = json.loads((job['stage'] / 'progress.json').read_text())
            except FileNotFoundError:
                snapshot = {'state': 'waiting'}
            # The wizard already polls here. A monotonic clock keeps elapsed
            # time accurate across page reloads and wall-clock adjustments.
            now = monotonic()
            snapshot['elapsed_seconds'] = int(now - job['started'])
            # The worker and supervisor share the host's monotonic clock.
            # Keep raw timestamps private and send only durations to the UI.
            if 'step_started' in snapshot:
                snapshot['step_seconds'] = max(0, int(now - snapshot.pop('step_started')))
            return snapshot
