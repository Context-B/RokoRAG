# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Check the selected engine before installation and initialize only with consent."""
import json

from scripts.deployment.docker_operations import DeploymentError
from scripts.deployment.workflow import ConsoleUI


def ensure_swarm(docker, *, assume_yes=False):
    def inspect():
        try:
            info = json.loads(docker.run('info', '--format', '{{json .}}'))
        except (OSError, ValueError, DeploymentError):
            raise DeploymentError('Cannot reach the selected Docker engine. Start Docker or select the correct '
                                  'connection with uv run python scripts/deploy.py engine.') from None
        if info.get('ServerErrors') or not info.get('OSType'):
            raise DeploymentError('The selected Docker engine did not return usable server information. Check its connection.')
        if info['OSType'] != 'linux':
            raise DeploymentError('This stack requires a Linux Docker engine. Switch Docker to Linux containers.')
        return info.get('Swarm', {})

    status = inspect()
    if status.get('LocalNodeState') == 'inactive':
        if assume_yes:
            print('No Docker Swarm found. Create one? Y/N: Y (--yes)', flush=True)
        else:
            while True:
                try:
                    answer = ConsoleUI().text('No Docker Swarm found. Create one? [y/N]: ').strip().lower()
                except EOFError:
                    raise DeploymentError('No Docker Swarm found. Rerun interactively or use --yes to authorize creation.') from None
                if answer in ('', 'n', 'no'):
                    raise DeploymentError('Installation stopped: Docker Swarm is required. No Swarm was created.')
                if answer in ('y', 'yes'):
                    break
                print('Enter Y or N.', flush=True)
        try:
            # Docker prints a worker join token on success; do not echo that output.
            docker.run('swarm', 'init')
        except DeploymentError:
            raise DeploymentError('Could not initialize Docker Swarm on the selected engine. '
                                  'Run docker swarm init against that engine to see the Docker error; '
                                  'if Docker requires an advertise address, select its reachable host IP. '
                                  'Then rerun installation.') from None
        status = inspect()
    state = status.get('LocalNodeState')
    if state == 'locked':
        raise DeploymentError('The selected Swarm manager is locked. Run docker swarm unlock against that engine, then retry.')
    if state == 'active' and not status.get('ControlAvailable'):
        raise DeploymentError('The selected engine is a Swarm worker, not a manager. Select a manager; '
                              'the installer will not change this node\'s Swarm membership.')
    if state != 'active' or not status.get('ControlAvailable'):
        raise DeploymentError('Docker Swarm manager is not ready. Check the selected engine\'s Swarm status and retry.')
    print('Docker Swarm manager: ready.\n', flush=True)
