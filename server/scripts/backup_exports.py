"""Linux host CLI: optional encrypted exports; production restore is not included."""
import argparse
import json
import os
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['provision-storage', 'status', 'configure', 'backup', 'disable', 'smtp', 'test-notification'])
    parser.add_argument('--config', type=Path, default=Path('/var/lib/rokorag/installations/rokorag/settings.json'))
    parser.add_argument('--file', type=Path, help='Policy or SMTP JSON input; protect SMTP files with mode 0600.')
    args = parser.parse_args()
    if os.name != 'posix' or os.geteuid() != 0:
        parser.error('Run as root on the Linux Docker host.')
    from scripts.deployment.export_manager import Manager
    manager = Manager(args.config)
    from shared.ingress_client import call
    if args.action == 'smtp' and args.file and args.file.stat().st_mode & 0o077:
        parser.error('SMTP input may contain a password; protect the file with chmod 600.')
    payload = json.loads(args.file.read_text()) if args.file else {}
    print(json.dumps(call(args.action, payload, path=manager.store.root / 'control/control.sock'), indent=2))


if __name__ == '__main__':
    main()
