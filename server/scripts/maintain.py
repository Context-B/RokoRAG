"""Root-owned certificate renewal and resumable Swarm credential replacement."""
import argparse
import json
import sys
from pathlib import Path
from deployment.swarm.native_credentials import maintain
from scripts.deployment.docker_operations import DeploymentError


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--pair-again', action='store_true', help='Paste a new administrator-authorized pairing code; preserve application data.')
    parser.add_argument('--native-endpoint', help='Update only the gateway address, retaining the pinned Native identity.')
    args = parser.parse_args()
    try:
        maintain(args.config, pair_again=args.pair_again, native_endpoint=args.native_endpoint)
        return 0
    except (ValueError, OSError, DeploymentError) as error:
        message = 'Cannot read or persist installation state; check disk space and file permissions.' if isinstance(error, (OSError, json.JSONDecodeError)) else str(error)
        print('Native maintenance failed: ' + message, file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
