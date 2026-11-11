"""Preserve service replica counts across routine stops without redeployment."""
import json
from . import docker_operations as ops


def path(settings):
    return ops.state_path(settings).with_suffix('.stopped.json')


def remember(settings, docker, config, services):
    target = path(settings)
    if target.exists():
        return  # A repeated or interrupted stop must not overwrite counts with zero.
    counts = {}
    for name, service in services.items():
        if name.removeprefix(config['stack'] + '_') in ops.JOBS:
            continue
        replicated = service['Spec'].get('Mode', {}).get('Replicated')
        if replicated is None:
            raise ops.DeploymentError(f'{name} cannot be scaled; no services stopped.')
        counts[name] = {'id': service['ID'], 'replicas': replicated.get('Replicas', 1)}
    engine = json.loads(docker.run('info', '--format', '{{json .}}'))['ID']
    ops.write_json(target, {'engine_id': engine, 'stack': config['stack'], 'services': counts})


def restore(settings, docker, config, services):
    target = path(settings)
    if not services:
        raise ops.DeploymentError('The stack has been removed. Run deploy.py update with the saved --config to restore it.')
    if not target.exists():
        stopped = [name for name, value in services.items()
                   if name.removeprefix(config['stack'] + '_') not in ops.JOBS
                   and value['Spec'].get('Mode', {}).get('Replicated', {}).get('Replicas') == 0]
        if stopped:
            raise ops.DeploymentError('No saved stop record exists for zero-replica services. Run deploy.py update with the saved --config.')
        return [name for name in services if name.removeprefix(config['stack'] + '_') not in ops.JOBS]
    record = json.loads(target.read_text())
    engine = json.loads(docker.run('info', '--format', '{{json .}}'))['ID']
    if record['engine_id'] != engine or record['stack'] != config['stack']:
        raise ops.DeploymentError('Stop record belongs to another Docker installation.')
    for name, saved in record['services'].items():
        if name not in services or services[name].get('ID') != saved['id']:
            raise ops.DeploymentError(f'{name} was removed or replaced since stop. Run deploy.py update with the saved --config.')
    if record['services']:
        docker.run('service', 'scale', '--detach=true',
                   *(f'{name}={saved["replicas"]}' for name, saved in record['services'].items()))
    return [name for name, saved in record['services'].items() if saved['replicas'] > 0]
