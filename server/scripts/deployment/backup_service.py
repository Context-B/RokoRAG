"""Host-owned backup jobs and monitoring, independent of application PostgreSQL."""
import argparse
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
from scripts.deployment.installation_paths import service_code_root
import sys
import threading
import time

from scripts.deployment.backup_manager import Manager
from scripts.deployment.ingress_service import Server, install_unit, unit_text as ingress_unit


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(15)
        super().setup()

    def log_message(self, *args):
        pass

    def do_POST(self):
        status = 200
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 65536:
                raise ValueError('Invalid backup request size.')
            payload = json.loads(self.rfile.read(length))
            action = self.path.removeprefix('/')
            if action == 'status':
                result = self.server.manager.status()
            elif action in {'generate-key', 'verify-key'}:
                if not isinstance(payload, dict):
                    raise ValueError('Invalid recovery-key request.')
                manager = self.server.manager
                if not manager.busy.acquire(blocking=False):
                    raise ValueError('Another backup operation is in progress.')
                try:
                    from scripts.deployment.backup_recovery import generate_key, verify_key
                    if action == 'generate-key':
                        if payload:
                            raise ValueError('Key generation takes no parameters.')
                        result = generate_key(manager)
                    else:
                        identity = payload.get('identity')
                        if not isinstance(identity, str) or len(identity) > 2048:
                            raise ValueError('Supply the downloaded age recovery identity.')
                        result = verify_key(manager, identity)
                finally:
                    manager.busy.release()
            else:
                result = self.server.manager.enqueue(action, payload)
                status = 202
        except ValueError as error:
            status, result = 400, {'error': str(error)[:512]}
        except Exception:
            status, result = 503, {'error': 'Backup management is unavailable.'}
        body = json.dumps(result).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def unit_text(executable, working_directory, settings):
    return ingress_unit(executable, working_directory, settings).replace(
        'HTTPS certificate management', 'backup management').replace('deployment.ingress_service', 'deployment.backup_service')


def install(settings):
    if not sys.platform.startswith('linux') or os.geteuid() != 0:
        raise ValueError('Install backup management as root on the Linux Docker host.')
    # Fail installation before publishing a nonfunctional dashboard.
    import boto3
    import pyrage
    manager = Manager(settings)
    (manager.store.root / 'control').mkdir(mode=0o700, exist_ok=True)
    from scripts.deployment.backup_mount import directory
    directory(manager.config).mkdir(mode=0o700, exist_ok=True)
    install_unit('rokorag-backups-' + manager.config['stack'] + '.service', unit_text(
        str(Path(sys.executable).absolute()), str(service_code_root()), str(Path(settings).resolve())))


def worker(manager, stop):
    last_monitor = 0
    while not stop.is_set():
        try:
            manager.run_pending()
            if time.monotonic() - last_monitor >= 60:
                manager.monitor()
                last_monitor = time.monotonic()
        except Exception:
            # Failed/stale observations never confer protection. The worker must
            # continue after a transient Docker outage or an interrupted install.
            pass
        stop.wait(2)


def main():
    if not sys.platform.startswith('linux'):
        raise ValueError('Backup management runs on the Linux Docker host.')
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', required=True, type=Path)
    args = parser.parse_args()
    manager = Manager(args.config)
    control = manager.store.root / 'control'
    control.mkdir(mode=0o700, exist_ok=True)
    path = control / 'control.sock'
    path.unlink(missing_ok=True)
    stop = threading.Event()
    with Server(str(path), Handler) as server:
        os.chmod(path, 0o600)
        server.manager = manager
        thread = threading.Thread(target=worker, args=(manager, stop), daemon=True)
        thread.start()
        try:
            server.serve_forever()
        finally:
            stop.set()


if __name__ == '__main__':
    main()
