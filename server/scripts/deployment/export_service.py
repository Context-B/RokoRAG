"""Private export-control socket and independent scheduled worker."""
import argparse
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
from scripts.deployment.installation_paths import service_code_root
import sys
import threading

from scripts.deployment.export_manager import Manager
from shared.audit_context import AuditContext
from shared.native_audit import NativeAuditError
from scripts.deployment.ingress_service import Server, install_unit, unit_text


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.request.settimeout(15)
        status = 200
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 16384:
                raise ValueError('Invalid request size.')
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError('Expected an object.')
            action = self.path.removeprefix('/')
            attribution = payload.pop('_audit_context', None)
            if action != 'status' and attribution is None:
                raise ValueError('Audit identity is required for a management request.')
            context = AuditContext(**attribution) if attribution is not None else None
            result = self.server.manager.operation(action, payload, audit_context=context)
        except NativeAuditError:
            status, result = 503, {'error': 'Audit recording was not confirmed. The operation may have completed; inspect its state before retrying.'}
        except (ValueError, TypeError, KeyError):
            status, result = 400, {'error': 'Export request rejected. Check configuration, storage and active job status.'}
        except Exception:
            status, result = 503, {'error': 'Export management is unavailable.'}
        body = json.dumps(result).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def install(settings):
    manager = Manager(settings)
    (manager.store.root / 'control').mkdir(mode=0o700, exist_ok=True)
    # Enrollment is performed once by setup before rendering Docker binds.
    # The permanent runtime install must preserve its result and all policy.
    unit = unit_text(str(Path(sys.executable).absolute()), str(service_code_root()),
                     str(Path(settings).resolve())).replace('HTTPS certificate management', 'backup exports').replace(
                         'deployment.ingress_service', 'deployment.export_service')
    install_unit('rokorag-exports-' + manager.config['stack'] + '.service', unit)


def stop_for_reset(config):
    import subprocess
    from scripts.deployment.installation_paths import installation_directory
    from scripts.deployment.backup_store import Store
    name = 'rokorag-exports-' + config['stack'] + '.service'
    if not Path('/etc/systemd/system', name).exists():
        return
    subprocess.run(['systemctl', 'disable', '--now', name], check=True)
    store = Store(installation_directory(config['stack']) / 'backup-exports')
    policy = store.get('policy', {})
    policy['enabled'] = False
    store.put('policy', policy)
    store.put('smtp', None)
    (store.root / 'smtp-password').unlink(missing_ok=True)
    print('Backup exports retained; scheduling disabled. Reconfigure after fresh setup.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    manager = Manager(args.config)
    # Only the service executes jobs. CLI and Console both use its socket.
    import fcntl
    with (manager.store.root / 'service.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        active = manager.store.active()
        if active and active['state'] == 'running':
            manager.store.progress(active['id'], 'interrupted', 'Export service restarted during a backup. Inspect staging before retrying.', 'failed')
            manager.store.put('last_failure', 'An export was interrupted; incomplete staging may require host cleanup.')
        control = manager.store.root / 'control'
        control.mkdir(mode=0o700, exist_ok=True)
        socket = control / 'control.sock'
        socket.unlink(missing_ok=True)
        stop = threading.Event()
        def work():
            while not stop.wait(2):
                try:
                    manager.run_pending()
                except Exception:
                    manager.store.put('last_failure', 'Export worker failed; inspect host service and local state storage.')
        def monitor():
            while not stop.is_set():
                try:
                    manager.monitor()
                except Exception:
                    manager.store.put('notification_error', 'Export monitoring failed; check the host service.')
                stop.wait(300)
        with Server(str(socket), Handler) as server:
            os.chmod(socket, 0o600)
            server.manager = manager
            threading.Thread(target=work, daemon=True).start()
            threading.Thread(target=monitor, daemon=True).start()
            try:
                server.serve_forever()
            finally:
                stop.set()


if __name__ == '__main__':
    main()
