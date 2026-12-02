"""Remove one Docker installation through reset(), using inventory() to verify ownership.

Confirmed resets remove Docker resources and host credentials and journal progress on disk.
"""
import json
import sys
from uuid import UUID

from . import docker_operations as ops
from scripts.stack_lifecycle import remove_stack, stack_services


def identity(kind, obj):
    return obj['CreatedAt'] if kind == 'volume' else obj.get('ID', obj.get('Id'))


def inventory(docker, config):
    stack = config['stack']
    resources = {kind: {} for kind in ('container', 'volume', 'secret', 'config', 'network')}

    def add(kind, name, expected=None):
        obj = docker.inspect(kind, name)
        if obj is None:
            return
        actual = identity(kind, obj)
        if not actual or (expected is not None and actual != expected):
            raise ops.DeploymentError(f'Reset refused: {kind} {name} identity changed.')
        resources[kind][name] = actual

    for name, created in config.get('volumes', {}).items():
        if not name.startswith((stack + '_', stack + '-')):
            raise ops.DeploymentError(f'Reset refused: volume {name} is outside the installation namespace.')
        add('volume', name, created)
    for ref in config.get('secrets', {}).values():
        if not ref['name'].startswith(stack + '_'):
            raise ops.DeploymentError('Reset refused: secret is outside the installation namespace.')
        obj = docker.inspect('secret', ref['name'])
        if obj and obj['Spec'].get('Labels', {}).get('rokorag.fingerprint') != ref['fingerprint']:
            raise ops.DeploymentError('Reset refused: saved secret fingerprint does not match.')
        add('secret', ref['name'])
    pairing = config.get('native_pairing', {})
    if pairing.get('secret_name') and pairing.get('secret_id'):
        add('secret', pairing['secret_name'], pairing['secret_id'])
    for service in stack_services(docker, stack).values():
        spec = service['Spec']['TaskTemplate']['ContainerSpec']
        for ref in spec.get('Configs', []):
            name = ref['ConfigName']
            if name.startswith(stack + '_'):
                add('config', name, ref['ConfigID'])
    for kind in ('secret', 'config', 'network'):
        for label in ('com.docker.stack.namespace', 'rokorag.pairing', 'rokorag.identity'):
            names = docker.run(kind, 'ls', '--filter', f'label={label}={stack}', '--format', '{{.Name}}').split()
            for name in names:
                obj = docker.inspect(kind, name)
                labels = (obj.get('Spec', obj).get('Labels') or {}) if obj else {}
                if labels.get(label) != stack:
                    raise ops.DeploymentError('Reset resource ownership changed during inspection.')
                add(kind, name)
    ids = docker.run('ps', '-aq', '--filter', f'label=com.docker.stack.namespace={stack}').split()
    for cid in ids:
        obj = docker.inspect('container', cid)
        if obj is None:
            # Swarm may remove an exited task between listing and inspection.
            # A checked query distinguishes absence from a failed engine request.
            remaining = docker.run('ps', '-aq', '--no-trunc', '--filter', f'id={cid}').strip()
            if remaining:
                raise ops.DeploymentError(f'Reset container {cid} could not be inspected; it still exists. Nothing was deleted.')
            continue
        owner = (obj.get('Config', {}).get('Labels') or {}).get('com.docker.stack.namespace')
        if owner != stack:
            raise ops.DeploymentError(f'Reset container {cid} ownership mismatch: expected {stack!r}, found {owner!r}.')
        actual = identity('container', obj)
        if not actual:
            raise ops.DeploymentError(f'Reset container {cid} has no verifiable identity.')
        # Use the full immutable ID and the same snapshot that verified ownership.
        resources['container'][actual] = actual
    return resources


def reset(docker, config, settings, timeout):
    saved = ops.state_path(settings)
    journal = saved.with_suffix('.factory-reset.json')
    engine = json.loads(docker.run('info', '--format', '{{json .}}')).get('ID')
    if not engine or config.get('_engine_id', engine) != engine:
        raise ops.DeploymentError('Reset refused: Docker engine identity does not match.')
    if journal.exists():
        plan = json.loads(journal.read_text())
        if plan['engine_id'] != engine or plan['stack'] != config['stack']:
            raise ops.DeploymentError('Reset journal belongs to another installation.')
    else:
        plan = dict(engine_id=engine, stack=config['stack'], resources=inventory(docker, config))
    if 'association' not in plan:
        installation = config.get('tde', {}).get('installation_id')
        plan['association'] = {'installation_id': str(UUID(installation)),
            'native_identity': {key: value for key, value in config.get('native_pairing', {}).get('identity', {}).items()
                                if key in {'instance_id', 'endpoint', 'root', 'root_spki_sha256', 'server_name'}},
            'purposes': [1]} if installation else None
        plan['removed'] = []
    current_id = config.get('tde', {}).get('installation_id')
    if current_id and plan['association'] and str(UUID(current_id)) != plan['association']['installation_id']:
        raise ops.DeploymentError('Reset journal belongs to another installation UUID.')
    # Check every captured identity before stopping any services, including on retries.
    for kind, resources in plan['resources'].items():
        for name, expected in resources.items():
            obj = docker.inspect(kind, name)
            if obj is not None and identity(kind, obj) != expected:
                raise ops.DeploymentError(f'Reset refused: {kind} {name} was replaced.')
    print('FACTORY RESET: permanently delete application data, credentials and Docker application identity.')
    print('Stack services will be removed. Windows Native Agent and its authorizations remain.')
    for kind, resources in plan['resources'].items():
        for name in sorted(resources):
            print(f'  {kind}: {name}')
    print(f'  Clear deployment state and recovery journals: {saved}')
    print('Settings and installation binaries are retained. Fresh Native pairing is required on the next setup.')
    if not sys.stdin.isatty():
        print('Factory reset requires an interactive administrator and exact reset confirmation. Nothing deleted.')
        return False
    try:
        confirmed = input(f'Type "reset {config["stack"]}" to permanently delete this data: ')
    except EOFError:
        confirmed = ''
    if confirmed != 'reset ' + config['stack']:
        print('Factory reset cancelled. Nothing deleted.')
        return False
    # Preserve identities across interrupted resets; never adopt replacement resources.
    ops.write_json(journal, plan)
    if plan['association']:
        retained = saved.parent / 'retained-keys' / (plan['association']['installation_id'] + '.json')
        retained.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        ops.write_json(retained, plan['association'])
        print('Native encryption key retained indefinitely. Recovery reference: ' + str(retained))
    if plan['association']:
        from .tde import stop_loader
        stop_loader(config)
    if sys.platform.startswith('linux'):
        from .export_service import stop_for_reset
        stop_for_reset(config)
    # Prevent scheduled retirement from updating Keycloak services during removal.
    from . import identity_maintenance
    timer = identity_maintenance.timer_name(config)
    if (identity_maintenance.UNIT_DIRECTORY / (timer + '.timer')).exists():
        identity_maintenance.stop_timer(timer)
    remove_stack(docker, config['stack'], timeout)
    for kind, resources in plan['resources'].items():
        for name, expected in resources.items():
            obj = docker.inspect(kind, name)
            if obj is None:
                continue
            if identity(kind, obj) != expected:
                raise ops.DeploymentError(f'Reset stopped: {kind} {name} was replaced. Rerun after inspection.')
            # No force: Docker refuses resources still used by another container/service.
            docker.run(kind, 'rm', name)
            plan['removed'].append([kind, name])
            ops.write_json(journal, plan)
    plan['data_removed'] = True
    ops.write_json(journal, plan)
    # The maintenance client belonged to the Keycloak database that was just removed.
    if identity_maintenance.directory(config).is_dir():
        with identity_maintenance.locked(config) as root:
            (root / 'state.json').unlink(missing_ok=True)
    if plan['association']:
        from .tde import clear_runtime_key
        clear_runtime_key(config)
    for companion in saved.parent.glob(saved.stem + '.*'):
        if companion not in (saved, journal) and companion.is_file():
            companion.unlink()
    cleared = {**config, **{key: {} for key in ops.STATE_FIELDS}, '_engine_id': engine}
    # Keep an empty state record so setup cannot reimport old migration backups.
    ops.save_state(saved, cleared)
    # Delete only this installation's host credentials, keeping the lock inode.
    # The explicit factory-reset confirmation above covers credential deletion;
    # ordinary stop/remove and pair-again never remove application data.
    from deployment.swarm.native_credentials import identity_directory
    controller = identity_directory(config)
    if controller.is_symlink():
        raise ops.DeploymentError('Reset refused: linked identity directory.')
    if controller.exists():
        from shared.native_enrollment import protect_directory
        protect_directory(controller)
        for relative in ('', 'replacement'):
            directory = controller / relative
            if directory.is_symlink():
                raise ops.DeploymentError('Reset refused: linked identity directory.')
            for filename in ('identity.json', 'key.pem', 'client.pem', 'replacement-ready'):
                (directory / filename).unlink(missing_ok=True)
    plan['complete'] = True
    ops.write_json(journal, plan)
    journal.unlink()
    print('Docker factory reset complete. Run setup to create a new installation and pairing.')
    return True
