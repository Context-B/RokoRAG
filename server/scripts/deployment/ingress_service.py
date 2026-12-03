"""Narrow, root-owned ingress API. Socket is mounted only in the Console."""
import argparse
from http.server import BaseHTTPRequestHandler
import json
import logging
import os
from pathlib import Path
from scripts.deployment.installation_paths import service_code_root
import socketserver
import subprocess
import sys
import threading
import secrets
import tempfile

from scripts.deployment.ingress_manager import Manager, write

logger = logging.getLogger(__name__)


class Server(socketserver.ThreadingMixIn, getattr(socketserver, 'UnixStreamServer', socketserver.TCPServer)):
    daemon_threads = True


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        action = self.path.removeprefix('/')
        status = 200
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if length < 0 or length > 9 * 1024 * 1024:
                raise ValueError('HTTPS request is too large.')
            payload = json.loads(self.rfile.read(length))
            manager = self.server.manager
            if action in {'validate', 'apply', 'recover', 'login-origin'}:
                # Long operations outlive the requesting browser and Console task.
                if not self.server.busy.acquire(blocking=False):
                    raise ValueError('Another HTTPS operation is in progress.')
                manager.save('job', {'state': 'running', 'message': action.capitalize() + ' in progress.'})
                def run():
                    try:
                        manager.operation(action, payload)
                    except Exception:
                        logger.exception('Background HTTPS operation failed: %s', action)
                        if manager.document('job', {}).get('state') == 'running':
                            manager.save('job', {'state': 'failed', 'message': 'HTTPS operation failed. Inspect host service diagnostics for the underlying error.'})
                    finally:
                        self.server.busy.release()
                threading.Thread(target=run, daemon=True).start()
                result = {'accepted': True}
                status = 202
            else:
                if action != 'status' and self.server.busy.locked():
                    raise ValueError('Another HTTPS operation is in progress.')
                result = manager.operation(action, payload)
        except ValueError as error:
            status, result = 400, {'error': str(error)[:512]}
        except (KeyError, TypeError):
            status, result = 400, {'error': 'Invalid HTTPS request or another operation is in progress. Check the status page.'}
        except Exception:
            status, result = 503, {'error': 'HTTPS management is unavailable.'}
        body = json.dumps(result).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def unit_text(executable, working_directory, settings):
    paths = [str(executable), str(working_directory), str(settings)]
    if any(any(ord(c) < 32 or c in '\\"%$' for c in path) for path in paths):
        raise ValueError('Installation paths contain unsupported systemd characters.')
    # WorkingDirectory is a single path, not an ExecStart-style argument list.
    # Surrounding quotes are literal here and make an absolute path invalid.
    return f'''[Unit]
Description=RokoRAG HTTPS certificate management
After=docker.service network-online.target
Requires=docker.service
[Service]
Type=simple
WorkingDirectory={paths[1]}
ExecStart="{paths[0]}" -m scripts.deployment.ingress_service --config "{paths[2]}"
Restart=on-failure
RestartSec=5
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
[Install]
WantedBy=multi-user.target
'''


def install_unit(name, unit, *, restart=True):
    with tempfile.TemporaryDirectory(prefix='rokorag-systemd-') as temporary:
        candidate = Path(temporary) / name
        write(candidate, unit, 0o644)
        result = subprocess.run(['systemd-analyze', 'verify', str(candidate)],
                                capture_output=True, text=True)
        if result.returncode:
            details = (result.stderr or result.stdout).strip()
            raise ValueError(f'HTTPS management unit validation failed: {details}')
    write(Path('/etc/systemd/system') / name, unit, 0o644)
    subprocess.run(['systemctl', 'daemon-reload'], check=True)
    subprocess.run(['systemctl', 'enable', '--now', name], check=True)
    if restart:
        subprocess.run(['systemctl', 'restart', name], check=True)


def install(settings):
    manager = Manager(settings)
    control = manager.root / 'control'
    control.mkdir(mode=0o700, exist_ok=True)
    if not (control / 'bootstrap').exists():
        write(control / 'bootstrap', secrets.token_hex(32))
    if manager.config.get('ingress'):
        from scripts.deployment import docker_operations as ops
        from scripts.deployment.ingress_render import dynamic
        write(manager.root / 'dynamic' / 'tls.yml', dynamic(manager.config['ingress'], (control / 'bootstrap').read_text()))
        write(manager.root / 'dynamic' / 'navigation.yml', (ops.ROOT / 'deployment/traefik/dynamic.yml').read_bytes())
    if not sys.platform.startswith('linux') or os.geteuid() != 0:
        raise ValueError('Install HTTPS management as root on the Linux Docker host.')
    # systemd quoting is not shell quoting; reject directive/control injection.
    # Preserve the venv executable path: resolving its symlink would run the
    # base interpreter without the application's dependencies on Linux.
    paths = [str(Path(sys.executable).absolute()), str(service_code_root()), str(manager.settings)]
    unit = unit_text(*paths)
    name = 'rokorag-ingress-' + manager.config['stack'] + '.service'
    install_unit(name, unit)


def main():
    if not sys.platform.startswith('linux'):
        raise ValueError('The ingress host service runs only on Linux.')
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', required=True, type=Path)
    args = parser.parse_args()
    manager = Manager(args.config)
    control = manager.root / 'control'
    control.mkdir(mode=0o700, exist_ok=True)
    path = control / 'control.sock'
    path.unlink(missing_ok=True)
    job = manager.document('job', {})
    if job.get('state') == 'running':
        manager.save('job', {'state': 'failed', 'message': 'Host service restarted during an HTTPS operation. Inspect status and revalidate or use CLI recovery.'})
    with Server(str(path), Handler) as server:
        os.chmod(path, 0o600)
        server.manager = manager
        server.busy = threading.Lock()
        server.serve_forever()


if __name__ == '__main__':
    main()
