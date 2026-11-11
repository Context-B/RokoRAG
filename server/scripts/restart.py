# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Interactively restart running services in an existing Swarm stack."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if __package__ in {None, ''}:
    sys.path.insert(0, str(ROOT))

from scripts.deployment.docker_operations import (Docker, DeploymentError, DEFAULT_CONFIG, JOBS,
                                  WSL_CONFIG, read_settings, wait_services)
from deployment.swarm.docker_target import label
from scripts.deployment.docker_operations import verify_installation_engine


def restartable_services(docker: Docker, stack: str) -> list[str]:
    names = docker.run('service', 'ls', '--filter',
                       f'label=com.docker.stack.namespace={stack}',
                       '--format', '{{.Name}}').splitlines()
    names = [name for name in names if name.startswith(stack + '_')]
    if not names:
        return []
    services = docker.services(names)
    return sorted(name for name, service in services.items()
                  if name.removeprefix(stack + '_') not in JOBS
                  and service['Spec'].get('Labels', {}).get('com.docker.stack.namespace') == stack
                  and service['Spec'].get('Mode', {}).get('Replicated', {}).get('Replicas', 0) > 0)


def choose_services(names: list[str], stack: str) -> list[str]:
    all_number = len(names) + 1
    print(f'Running services in stack {stack}:')
    for number, name in enumerate(names, 1):
        print(f'  {number}. {name}')
    print(f'  {all_number}. All ({len(names)} services)')
    print('  0. Exit')
    while True:
        try:
            choice = input('Select a number: ').strip()
        except EOFError:
            return []
        if choice == '0':
            return []
        if choice.isdecimal():
            number = int(choice)
            if 1 <= number <= len(names):
                return [names[number - 1]]
            if number == all_number:
                try:
                    confirmation = input(f'Restart all {len(names)} services in {stack}? [y/N]: ').strip().casefold()
                except EOFError:
                    return []
                return names if confirmation in {'y', 'yes'} else []
        print(f'Enter a number from 0 to {all_number}.')


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path,
                        default=WSL_CONFIG if WSL_CONFIG.exists() else DEFAULT_CONFIG,
                        help='Saved Swarm deployment settings (defaults to the WSL installation when present).')
    parser.add_argument('--timeout', type=int, default=600,
                        help='Maximum seconds to wait for each service (default: 600).')
    parser.add_argument('--all', action='store_true', help='Restart all running application services without a selection menu.')
    args = parser.parse_args(argv)
    if args.timeout < 1:
        parser.error('--timeout must be positive')
    locks = ExitStack()
    try:
        config = read_settings(args.config)
        docker = Docker(config)
        verify_installation_engine(docker, config, args.config)
        if sys.platform.startswith('linux'):
            from shared.native_enrollment import installation_lock
            from scripts.deployment.installation_paths import installation_directory
            locks.enter_context(installation_lock(installation_directory(config['stack']) / 'identity'))
        names = restartable_services(docker, config['stack'])
        if not names:
            print(f'No running services found in stack {config["stack"]}.')
            return 1
        print(f'Docker target: {label(config)}')
        chosen = names if args.all else choose_services(names, config['stack'])
        if not chosen:
            print('No services restarted.')
            return 0
        for number, name in enumerate(chosen, 1):
            print(f'[{number}/{len(chosen)}] Restarting {name}...', flush=True)
            docker.run('service', 'update', '--force', '--detach=true', name)
            wait_services(docker, [name], args.timeout)
            print(f'[{number}/{len(chosen)}] {name} ready.', flush=True)
        print(f'Restarted {len(chosen)} service(s).')
        return 0
    except (DeploymentError, OSError, ValueError) as error:
        print(f'Restart failed: {error}', file=sys.stderr)
        return 1
    finally:
        locks.close()


if __name__ == '__main__':
    sys.exit(main())
