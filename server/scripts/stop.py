# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Stop the RokoRAG Docker installation, preserving persistent data."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if __package__ in {None, ''}:
    sys.path.insert(0, str(ROOT))

from scripts.stack_lifecycle import reject_running_compose_services, stack_services, wait_for_stack_stop, remove_stack
from deployment.swarm.docker_target import label
from scripts.deployment.docker_operations import Docker, DeploymentError, DEFAULT_CONFIG, JOBS, WSL_CONFIG, read_settings


def choose_mode() -> str | None:
    print('  1. Scale services to zero (keep the Swarm stack)')
    print('  2. Remove the Swarm stack (keep persistent volumes)')
    print('  3. Factory reset (permanently delete installation data)')
    print('  0. Exit')
    while True:
        try:
            choice = input('Select a number: ').strip()
        except EOFError:
            return None
        if choice in {'0', '1', '2', '3'}:
            return {'0': None, '1': 'scale', '2': 'remove', '3': 'reset'}[choice]
        print('Enter 0, 1, 2, or 3.')


def confirm(stack: str, mode: str, count: int) -> bool:
    action = 'scale to zero' if mode == 'scale' else 'remove the Swarm stack'
    try:
        answer = input(f'Stop {count} services in {stack}, {action}? [y/N]: ')
    except EOFError:
        return False
    return answer.strip().casefold() in {'y', 'yes'}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path,
                        default=WSL_CONFIG if WSL_CONFIG.exists() else DEFAULT_CONFIG)
    parser.add_argument('--mode', choices=('scale', 'remove', 'reset'), help='Reset deletes installation data and always requires typed confirmation.')
    parser.add_argument('--timeout', type=int, default=600)
    parser.add_argument('--yes', action='store_true', help='Accept the final stop confirmation.')
    args = parser.parse_args(argv)
    if args.timeout < 1:
        parser.error('--timeout must be positive')
    locks = ExitStack()
    try:
        config = read_settings(args.config)
        if sys.platform.startswith('linux'):
            from shared.native_enrollment import installation_lock
            from scripts.deployment.installation_paths import installation_directory
            locks.enter_context(installation_lock(installation_directory(config['stack']) / 'identity'))
        docker = Docker(config)
        from scripts.deployment.docker_operations import verify_installation_engine
        verify_installation_engine(docker, config, args.config)
        stack = config['stack']
        services = stack_services(docker, stack)
        reject_running_compose_services(docker, stack)
        print(f'Docker target: {label(config)} | stack: {stack}')
        print(f'Swarm services: {len(services)}')
        print('Normal stop modes preserve data. Factory reset deletes the listed installation data.')
        mode = args.mode or choose_mode()
        if mode is None:
            print('No services stopped.')
            return 0
        if mode == 'reset':
            from scripts.deployment.factory_reset import reset
            from scripts.deployment.docker_operations import load_configuration
            reset(docker, load_configuration(args.config), args.config, args.timeout)
            return 0
        if mode == 'scale' and not services:
            raise DeploymentError('No Swarm services exist to scale; use remove mode or start the installation.')
        affected = (len(services) if mode == 'remove' else
                    sum(name.removeprefix(stack + '_') not in JOBS for name in services))
        if not args.yes and not confirm(stack, mode, affected):
            print('No services stopped.')
            return 0
        if mode == 'remove':
            print(f'Removing Swarm stack {stack}...', flush=True)
            remove_stack(docker, stack, args.timeout)
        else:
            names = []
            for name, service in sorted(services.items()):
                if name.removeprefix(stack + '_') in JOBS:
                    continue
                if 'Replicated' not in service['Spec'].get('Mode', {}):
                    raise DeploymentError(f'{name} cannot be scaled to zero; use remove mode.')
                names.append(name)
            if names:
                from scripts.deployment.lifecycle_state import remember
                remember(args.config, docker, config, services)
                print(f'Scaling {len(names)} services to zero...', flush=True)
                docker.run('service', 'scale', '--detach=true', *(name + '=0' for name in names))
            wait_for_stack_stop(docker, stack, args.timeout, removed=False)
        print(f'RokoRAG Docker installation stopped ({mode}). Run scripts/start.py to start it again.')
        return 0
    except (DeploymentError, OSError, ValueError) as error:
        print(f'Stop failed: {error}', file=sys.stderr)
        return 1
    finally:
        locks.close()


if __name__ == '__main__':
    sys.exit(main())
