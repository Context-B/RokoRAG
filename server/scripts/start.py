# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Start a stopped RokoRAG Docker installation from its saved configuration."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if __package__ in {None, ''}:
    sys.path.insert(0, str(ROOT))

from scripts.deployment import docker_operations
from deployment.swarm.docker_target import label
from scripts.deployment.docker_operations import Docker, DeploymentError, DEFAULT_CONFIG, WSL_CONFIG, read_settings, state_path
from scripts.stack_lifecycle import stack_services
from scripts.deployment.lifecycle_state import restore, path as stop_record_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path,
                        default=WSL_CONFIG if WSL_CONFIG.exists() else DEFAULT_CONFIG)
    parser.add_argument('--timeout', type=int, default=900)
    args = parser.parse_args(argv)
    if args.timeout < 1:
        parser.error('--timeout must be positive')
    try:
        print(f'Deployment settings: {args.config.resolve()}', flush=True)
        config = read_settings(args.config)
        if not state_path(args.config).exists():
            raise DeploymentError('No saved deployment state exists; run the deployment setup first.')
        docker = Docker(config)
        print(f'Docker target: {label(config)} | stack: {config["stack"]}', flush=True)
        docker_operations.verify_installation_engine(docker, config, args.config)
        with ExitStack() as locks:
            if sys.platform.startswith('linux'):
                from shared.native_enrollment import installation_lock
                from scripts.deployment.installation_paths import installation_directory
                locks.enter_context(installation_lock(installation_directory(config['stack']) / 'identity'))
            if state_path(args.config).with_suffix('.factory-reset.json').exists():
                raise DeploymentError('A factory reset is incomplete. Finish reset before starting.')
            names = restore(args.config, docker, config, stack_services(docker, config['stack']))
            docker_operations.wait_services(docker, names, args.timeout)
            if config.get('native_agent'):
                docker_operations.verify_native(docker, config)
            stop_record_path(args.config).unlink(missing_ok=True)
        print('Application services started using their existing images, configuration, and credentials.')
        return 0
    except (DeploymentError, OSError, ValueError) as error:
        print(f'Start failed: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
