# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Reconcile saved chat clients without Docker access or persisted key material."""
import logging
import os
from pathlib import Path
import signal
import socket
import subprocess
import time
import shutil
import base64
import json
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID
from urllib.request import urlopen

import psycopg

from shared.chat_clients import ChatClientStore
from shared.provider_credentials import ProviderCredentialClient
from mcp_service.tunnel_diagnostics import MARKER, TunnelDiagnostics


logger = logging.getLogger(__name__)


class Manager:
    def __init__(self, store=None, credentials=None):
        self.store = store or ChatClientStore()
        self.credentials = credentials or ProviderCredentialClient()
        self.children = {}
        self.retry_at = {}
        self.diagnostics = {}
        self.probes = ThreadPoolExecutor(max_workers=1, thread_name_prefix='chat-setup')
        self.probe_job = None

    def report(self, row, state, message='', test_result=None):
        output = self.diagnostics.get(row['id'])
        if output and output.cloudflare_authentication_failure() and state != 'disabled':
            state = 'failed'
            message = ('Cloudflare rejected the tunnel credentials. Replace the token in Connect Cloudflare tunnel '
                       'and select Save and verify. Chat authorization has not started.')
            if test_result is not None:
                test_result = 'Tunnel diagnostics failed: Cloudflare rejected the credentials.'
        snapshot = output.snapshot() if output else ''
        if snapshot:
            message += MARKER + snapshot
        self.store.report(row, state, message, test_result=test_result)

    def stop(self, key):
        child = self.children.pop(key, None)
        if child:
            process = child['process']
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            if child.get('reader'):
                child['reader'].join(timeout=2)

    def close(self):
        for key in list(self.children):
            self.stop(key)

    def start(self, row, fingerprint, testing):
        if row.get('credential_endpoint') != 'https://api.cloudflare.com':
            raise ValueError('Only Cloudflare tunnel credentials are supported')
        secret = self.credentials.resolve(row['credential_id'], row['credential_endpoint'])
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            port = listener.getsockname()[1]
        # Cloudflare tokens embed the tunnel UUID. Check it without logging the token.
        try:
            payload = json.loads(base64.b64decode(secret, validate=True))
            if str(UUID(payload['t'])) != row['tunnel_id']:
                raise ValueError()
        except (ValueError, KeyError, TypeError):
            raise ValueError('Cloudflare token does not match the configured tunnel') from None
        executable = shutil.which('cloudflared')
        if not executable:
            raise ValueError('cloudflared is not installed')
        # TCP avoids stalled OAuth POST bodies and token renewal over QUIC.
        command = [executable, 'tunnel', '--no-autoupdate', '--protocol', 'http2',
                   '--metrics', f'127.0.0.1:{port}', 'run']
        # Give the child only required environment. No DB/Native credentials inherited.
        env = {k: os.environ[k] for k in ('PATH', 'HOME', 'SSL_CERT_FILE', 'SSL_CERT_DIR') if k in os.environ}
        env['TUNNEL_TOKEN'] = secret
        output = self.diagnostics.setdefault(row['id'], TunnelDiagnostics())
        output.begin_attempt()
        output.add('Starting tunnel diagnostics.' if testing else 'Starting tunnel connection.')
        try:
            process = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            reader = output.capture(process.stdout, secret)
        finally:
            env.clear()
            secret = None
        self.children[row['id']] = dict(process=process, fingerprint=fingerprint,
            port=port, started=time.monotonic(), testing=testing, reader=reader)

    def tick(self):
        rows = self.store.clients()
        ids = {r['id'] for r in rows}
        for key in set(self.children)-ids:
            self.stop(key)
        for key in set(self.diagnostics)-ids:
            self.diagnostics.pop(key, None)
        for row in rows:
            key = row['id']
            provider = row.get('provider', 'openai')
            allowed = os.environ.get('MCP_ENABLED', 'true') == 'true' and (
                provider == 'openai' and os.environ.get('MCP_OPENAI_ENABLED', 'true') == 'true'
                or provider == 'claude')
            if not allowed:
                self.stop(key)
                self.report(row, 'disabled', 'MCP or this provider is disabled.')
                continue
            fingerprint = (row['revision'], row['credential_revision'], row['test_requested'])
            child = self.children.get(key)
            if child and (child['fingerprint'] != fingerprint or row['credential_updating']):
                self.stop(key)
                child = None
            testing = row['test_requested'] > row['test_completed']
            if row['credential_updating']:
                self.report(row, 'failed', 'Credential update pending. Retry the key save in configuration.')
                continue
            if not row['enabled'] and not testing:
                self.stop(key)
                self.report(row, 'disabled')
                continue
            if not child:
                retry = self.retry_at.get(key)
                if retry and retry[0] == fingerprint and time.monotonic() < retry[1]:
                    self.report(row, 'failed', 'Connection unavailable. Retrying within 30 seconds; check Native connectivity, tunnel ID and provider permissions.')
                    continue
                try:
                    self.start(row, fingerprint, testing)
                    self.report(row, 'testing' if testing else 'connecting')
                except Exception as error:
                    # Neither Native RPC errors nor client output may disclose keys.
                    logger.exception('Tunnel start failed for client %s: %s', key, type(error).__name__)
                    self.retry_at[key] = (fingerprint, time.monotonic()+30)
                    safe_reason = str(error) if type(error) is ValueError and str(error) in {'Cloudflare token does not match the configured tunnel', 'cloudflared is not installed', 'Only Cloudflare tunnel credentials are supported'} else 'Could not start tunnel. Check Cloudflare and Native credential access.'
                    self.report(row, 'failed', safe_reason,
                                      'Failed to start diagnostics' if testing else None)
                continue
            code = child['process'].poll()
            if child['testing']:
                if code is None:
                    try:
                        with urlopen(f"http://127.0.0.1:{child['port']}/ready", timeout=2) as response:
                            if response.status == 200:
                                code = 0
                    except OSError:
                        pass
                if code is None and time.monotonic()-child['started'] < 90:
                    self.report(row, 'testing')
                    continue
                self.stop(key)
                self.report(row, 'pending' if row['enabled'] else 'disabled',
                    test_result='Tunnel diagnostics passed; chat search is not verified.' if code == 0 else
                    'Diagnostics failed or timed out. Check tunnel association, key permissions and outbound HTTPS.')
            elif code is not None:
                logger.error('Tunnel process for client %s exited with code %s.', key, code)
                self.stop(key)
                self.retry_at[key] = (fingerprint, time.monotonic()+30)
                self.report(row, 'failed', 'Tunnel process exited. Retrying within 30 seconds; check the key and tunnel permissions.')
            else:
                try:
                    with urlopen(f"http://127.0.0.1:{child['port']}/ready", timeout=2) as response:
                        ready = response.status == 200
                except Exception as error:
                    logger.debug('Tunnel readiness check failed for client %s: %s',
                                 key, type(error).__name__, exc_info=True)
                    ready = False
                self.report(row, 'connected' if ready else 'connecting',
                    '' if ready else 'Waiting for tunnel readiness. Check outbound connectivity, credential permissions and tunnel association.')
        Path('/tmp/rokorag-tunnel-manager-heartbeat').touch()
        try:
            self.check_setup(rows)
        except Exception:
            # Optional setup evidence must never take down working tunnels.
            logger.exception('Claude setup verification unavailable; retrying on the next reconciliation.')

    def check_setup(self, rows):
        from shared.chat_setup import SetupStore, tunnel_ready
        from shared.chat_setup_probe import verify
        if self.probe_job and not self.probe_job.done():
            return
        for row in rows:
            if row.get('provider') not in {'claude', 'openai'} or row.get('credential_endpoint') != 'https://api.cloudflare.com' or not tunnel_ready(row) or not row.get('runtime_ready'):
                continue
            store = SetupStore()
            setup = store.get_setup(row)
            if setup and setup['status'] == 'checking':
                store.query('''UPDATE ai.chat_setup SET status='failed',checks=%s::jsonb
                    WHERE client_id=%s AND attempt=%s AND status='checking'
                    AND updated_at < now()-interval '2 minutes' ''',
                    (json.dumps([{'label': 'Verification was interrupted. Retry public-address verification.', 'ok': False}]),
                     row['id'], setup['attempt']), fetch=False)
            if setup and setup['phase'] == 'address' and setup['status'] == 'pending':
                claimed = store.query('''UPDATE ai.chat_setup SET status='checking',updated_at=now()
                    WHERE client_id=%s AND attempt=%s AND status='pending' RETURNING *''', (row['id'], setup['attempt']))
                if claimed:
                    def run(row=row, setup=setup):
                        try:
                            checks, success = verify(row, setup)
                        except Exception:
                            checks, success = [{'label': 'Verification interrupted. Retry verification.', 'ok': False}], False
                        store.finish_probe(setup, checks, success)
                    self.probe_job = self.probes.submit(run)
                    break


def main():
    import sys
    heartbeat = Path('/tmp/rokorag-tunnel-manager-heartbeat')
    if '--health' in sys.argv:
        raise SystemExit(0 if heartbeat.exists() and time.time()-heartbeat.stat().st_mtime < 120 else 1)
    manager = Manager()
    stopping = False
    def stop(*_):
        nonlocal stopping
        stopping = True
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    # One manager owns all child processes, including during rolling updates.
    with psycopg.connect(manager.store.database_url, autocommit=True) as lock:
        if not lock.execute("SELECT pg_try_advisory_lock(746228419)").fetchone()[0]:
            raise SystemExit('Another tunnel manager owns the runtime.')
        try:
            while not stopping:
                try:
                    lock.execute('SELECT 1')
                    manager.tick()
                except Exception as error:
                    # Fail closed if configuration/ownership cannot be checked.
                    logger.exception('Tunnel reconciliation failed: %s', type(error).__name__)
                    manager.close()
                    print('Tunnel reconciliation unavailable; connections stopped.', flush=True)
                for _ in range(5):
                    if stopping:
                        break
                    time.sleep(1)
        finally:
            manager.close()


if __name__ == '__main__':
    main()
