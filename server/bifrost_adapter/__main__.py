# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC
"""Supervise the loopback-only Bifrost child and the RokoRAG policy adapter."""
import asyncio
import json
import os
import secrets
import subprocess
import tempfile
from pathlib import Path

import httpx
import uvicorn

from bifrost_adapter.runtime import Gateway, create_app
from shared.bifrost_settings import environment_value


async def run():
    """Start the loopback runtime and HTTP adapter using the configured master key."""
    master_key = environment_value('BIFROST_MASTER_KEY')
    if not master_key:
        raise RuntimeError('The model gateway authentication secret is missing.')
    token = secrets.token_urlsafe(32)
    # Bifrost state is disposable. RokoRAG's PostgreSQL registry is authoritative.
    # Provider keys are supplied per request and never written into this state.
    with tempfile.TemporaryDirectory(prefix='rokorag-bifrost-') as directory:
        root = Path(directory)
        (root / 'empty.json').write_text('{}')
        config = {'$schema': 'https://www.getbifrost.ai/schema', 'version': 2, 'setup_token': token,
            'client': {'allow_direct_keys': True, 'enable_logging': False,
                       'disable_content_logging': True, 'dump_errors_in_console_logs': False,
                       'allow_per_request_content_storage_override': False,
                       'allow_per_request_raw_override': False},
            'config_store': {'enabled': True, 'type': 'sqlite', 'config': {'path': str(root / 'config.db')}},
            'framework': {'pricing': {'pricing_url': 'file://' + str(root / 'empty.json'),
                                     'model_parameters_url': 'file://' + str(root / 'empty.json'),
                                     'mcp_library_sync_interval': 0,
                                     'pricing_sync_interval': 86400}},
            'providers': {},
            'plugins': [{'name': 'telemetry', 'enabled': False}]}
        (root / 'config.json').write_text(json.dumps(config))
        env = {k: v for k, v in os.environ.items() if k in {'PATH', 'HOME', 'SSL_CERT_FILE', 'SSL_CERT_DIR'}}
        env.update(APP_HOST='127.0.0.1', APP_PORT='8080', APP_DIR=directory,
                   BIFROST_SETUP_TOKEN=token, LOG_LEVEL='warn', LOG_STYLE='json')
        gateway = Gateway(setup_token=token)
        child = None
        server = None
        try:
            child = subprocess.Popen(['/usr/local/bin/bifrost', '-host', '127.0.0.1', '-port', '8080', '-app-dir', directory, '-log-level', 'warn'], env=env)
            for _ in range(60):
                if child.poll() is not None:
                    raise RuntimeError(f'Bifrost exited during startup (exit {child.returncode}).')
                try:
                    if (await gateway.client.get('/health', timeout=1)).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(1)
            else:
                raise RuntimeError('Bifrost did not become ready within 60 seconds.')
            app = create_app(gateway, master_key)
            server = uvicorn.Server(uvicorn.Config(app, host='0.0.0.0', port=4000, access_log=False))
            async def watch():
                while child.poll() is None and not server.should_exit:
                    await asyncio.sleep(1)
                server.should_exit = True
            watcher = asyncio.create_task(watch())
            try:
                await server.serve()
                if child.poll() is not None:
                    raise RuntimeError(f'Bifrost exited unexpectedly (exit {child.returncode}).')
            finally:
                watcher.cancel()
        finally:
            gateway.cache.close()
            await gateway.client.aclose()
            if child is not None and child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()


if __name__ == '__main__':
    asyncio.run(run())
