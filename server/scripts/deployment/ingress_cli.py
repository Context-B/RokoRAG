"""HTTPS administration and recovery on the Linux Docker host."""
import argparse
import base64
import getpass
import json
import time
from pathlib import Path


def main(argv=None):
    from scripts.deployment import docker_operations as ops
    from scripts.deployment.ingress_manager import Manager
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['configure', 'validate', 'apply', 'status', 'recover', 'install-service', 'login-origin'])
    login = parser.add_mutually_exclusive_group()
    login.add_argument('--origin', help='Existing public tunnel origin used for sign-in.')
    login.add_argument('--use-server-address', action='store_true', help='Restore sign-in to the configured server HTTPS address.')
    parser.add_argument('--config', type=Path, default=ops.DEFAULT_CONFIG)
    parser.add_argument('--hostname')
    parser.add_argument('--mode', choices=['manual', 'acme', 'generated'])
    parser.add_argument('--validity-days', type=int, default=365)
    parser.add_argument('--replace-ca', action='store_true', help='Replace the local CA; clients must install its new public certificate.')
    parser.add_argument('--challenge', choices=['http', 'cloudflare'], default='http')
    parser.add_argument('--email', default='')
    parser.add_argument('--staging', action='store_true')
    for name in ('certificate', 'key', 'pfx', 'trust', 'dns-token-file'):
        parser.add_argument('--' + name, type=Path)
    parser.add_argument('--encrypted-key', action='store_true')
    parser.add_argument('--no-wait', action='store_true', help='Return after queueing a long operation; inspect status separately.')
    args = parser.parse_args(argv)
    try:
        if args.action == 'login-origin':
            raise ValueError('Sign-in addresses are now connection-specific. Redeploy this release and use Chat clients to check the selected connection. No shared login-origin setting is used.')
        if args.action == 'install-service':
            from scripts.deployment.ingress_service import install
            install(args.config)
            return 0
        manager = Manager(args.config)
        payload = {}
        if args.action == 'configure':
            payload['profile'] = dict(version=1, hostname=args.hostname or '', mode=args.mode,
                                      challenge=args.challenge, email=args.email, staging=args.staging)
            if args.mode == 'generated':
                payload['profile']['validity_days'] = args.validity_days
                payload['replace_ca'] = args.replace_ca
            for name, file in [('certificate', args.pfx or args.certificate), ('key', args.key),
                               ('trust', args.trust), ('dns_token', args.dns_token_file)]:
                if file:
                    payload[name] = base64.b64encode(file.read_bytes()).decode()
            if args.pfx or args.encrypted_key:
                payload['password'] = getpass.getpass('Certificate/key password (not saved): ')
            if args.pfx:
                payload['format'] = 'pfx'
            if args.mode == 'acme' and args.challenge == 'cloudflare' and not args.dns_token_file:
                payload['dns_token'] = base64.b64encode(getpass.getpass('Cloudflare DNS API token: ').encode()).decode()
        # Use the host service when present so CLI and Console cannot race.
        path = manager.root / 'control' / 'control.sock'
        if path.exists():
            from shared.ingress_client import call
            result = call(args.action, payload, path)
            if result.get('accepted') and not args.no_wait:
                deadline, last = time.monotonic() + 900, ''
                while time.monotonic() < deadline:
                    result = call('status', path=path)
                    job = result.get('job', {})
                    message = job.get('message', '')
                    if message != last:
                        print(message, flush=True)
                        last = message
                    if job.get('state') == 'failed':
                        raise ValueError(message)
                    if job.get('state') in {'active', 'validated'}:
                        break
                    time.sleep(2)
                else:
                    raise ValueError('Operation is still running; inspect https status before retrying.')
        else:
            result = manager.operation(args.action, payload)
        print(json.dumps(result, indent=2))
        return 0
    except (ValueError, OSError) as error:
        print(str(error))
        return 1
