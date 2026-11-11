# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Shared, installation-scoped checks for stopping and starting RokoRAG."""
from __future__ import annotations

import json
import time

from scripts.deployment.docker_operations import Docker, DeploymentError, JOBS


def stack_services(docker: Docker, stack: str) -> dict[str, dict]:
    names = docker.run('service', 'ls', '--filter',
                       f'label=com.docker.stack.namespace={stack}',
                       '--format', '{{.Name}}').splitlines()
    names = [name for name in names if name.startswith(stack + '_')]
    services = docker.services(names) if names else {}
    if any(service['Spec'].get('Labels', {}).get('com.docker.stack.namespace') != stack
           for service in services.values()):
        raise DeploymentError('A listed service does not belong to the selected stack.')
    return services


def reject_running_compose_services(docker: Docker, stack: str) -> None:
    """Do not partially stop an installation mixed with running Compose services."""
    for project in (stack, stack + '-signoz'):
        ids = docker.run('ps', '-q', '--filter', f'label=com.docker.compose.project={project}').splitlines()
        if ids:
            raise DeploymentError(f'Another Compose service is running in {project}; stop it separately before stopping {stack}.')


def wait_for_stack_stop(docker: Docker, stack: str, timeout: int, *, removed: bool) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        services = stack_services(docker, stack)
        running = docker.run('ps', '-q', '--filter', f'label=com.docker.stack.namespace={stack}').strip()
        if not running and (not services if removed else all(
                name.removeprefix(stack + '_') in JOBS or
                service['Spec'].get('Mode', {}).get('Replicated', {}).get('Replicas') == 0
                for name, service in services.items())):
            return
        time.sleep(2)
    raise DeploymentError(f'Timed out waiting for the {stack} stack to stop.')


def remove_stack(docker: Docker, stack: str, timeout: int) -> None:
    """Remove the standalone initializer and retry asynchronous stack cleanup."""
    import hashlib
    def resource_name(value):
        return value if len(value) <= 63 else value[:46] + "_" + hashlib.sha256(value.encode()).hexdigest()[:16]
    deadline = time.monotonic() + timeout
    initializer = resource_name(stack + '_native_initialize')
    job = docker.inspect('service', initializer)
    if job:
        spec = job['Spec']
        if (spec.get('Name') != initializer or
                spec.get('Labels', {}).get('rokorag.pairing') != stack or
                'ReplicatedJob' not in spec.get('Mode', {})):
            raise DeploymentError(f'{initializer} is not this installation\'s initializer job; nothing was removed.')
        print(f'Removing Native initializer job {initializer}...', flush=True)
        docker.run('service', 'rm', initializer)
    last_error = None
    pending = {}
    while time.monotonic() < deadline:
        # A prior stack rm may have removed every service but left a network.
        pending = {}
        for kind in ('service', 'network', 'secret', 'config'):
            ids = docker.run(kind, 'ls', '--filter', f'label=com.docker.stack.namespace={stack}',
                             '--format', '{{.ID}}').split()
            if ids:
                pending[kind] = ids
        running = docker.run('ps', '-q', '--filter', f'label=com.docker.stack.namespace={stack}').strip()
        initializer_running = docker.run('ps', '-q', '--filter',
                                          f'label=com.docker.swarm.service.name={initializer}').strip()
        if not pending and not running and not initializer_running:
            return
        if pending:
            try:
                docker.run('stack', 'rm', '--detach=true', stack, stream=True)
                last_error = None
            except DeploymentError as error:
                last_error = error
            print(f'Waiting for {stack} services and networks to finish removal...', flush=True)
        time.sleep(min(2, max(0, deadline - time.monotonic())))
    detail = f' Last Docker error: {last_error}.' if last_error else ''
    raise DeploymentError(f'Timed out removing {stack}; remaining stack resources: {pending}. '
                          f'Check for other services or containers using its network.{detail}')
