"""Root-owned identity lifecycle; no credential is mounted into Console."""
import contextlib
import json
import os
from pathlib import Path
from scripts.deployment.installation_paths import service_code_root
import re
import secrets
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

from scripts.deployment.installation_paths import installation_directory
from scripts.deployment.ingress_manager import write


class MaintenanceError(ValueError):
    """A failed maintenance job, carrying only a fixed stage identifier."""

    def __init__(self, stage):
        super().__init__('Identity maintenance failed during ' + stage + '.')
        self.stage = stage


class RevokedError(ValueError):
    """Automated identity maintenance is off; human sign-in is unaffected."""

    def __init__(self):
        super().__init__('Automated identity maintenance is unavailable because it was revoked. '
                         'Human sign-in still works. Run scripts/deploy.py identity-recovery --status, '
                         'then use host recovery to restore maintenance access.')


def directory(config):
    return installation_directory(config['stack']) / 'identity-maintenance'


@contextlib.contextmanager
def locked(config):
    if not sys.platform.startswith('linux') or os.geteuid() != 0:
        raise ValueError('Identity maintenance must run as root on the Docker deployment host.')
    import fcntl
    root = directory(config)
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(root, 0o700)
    with (root / 'lock').open('a') as stream:
        os.chmod(root / 'lock', 0o600)
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield root


def read(root):
    path = root / 'state.json'
    return json.loads(path.read_text()) if path.exists() else {}


def save(root, state):
    write(root / 'state.json', json.dumps(state), 0o600)


def job(docker, config, action, values=None, credential=None, *, bootstrap=False):
    """Create a disposable Swarm task, execute fixed code with stdin, remove task."""
    name = config['stack'] + '-identity-job-' + uuid4().hex[:12]
    spec = json.loads(docker.run('service', 'inspect', config['stack'] + '_console'))[0]['Spec']
    task = spec['TaskTemplate']
    container = task['ContainerSpec']
    env = dict(item.split('=', 1) for item in container.get('Env', []))
    mapping = json.loads(env.get('ROKORAG_SECRET_ENV', '{}'))
    for key in list(env):
        if key.startswith('KEYCLOAK_BOOTSTRAP_'):
            env.pop(key)
    mapping.pop('KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD', None)
    mounts = [s for s in container.get('Secrets', [])
              if s['File']['Name'] != 'KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD']
    if bootstrap:
        kc = json.loads(docker.run('service', 'inspect', config['stack'] + '_keycloak'))[0]['Spec']['TaskTemplate']['ContainerSpec']
        source = next((s for s in kc.get('Secrets', []) if s['File']['Name'] == 'KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD'), None)
        if not source:
            raise ValueError('Bootstrap access is unavailable; use offline identity recovery.')
        mounts.append(source)
        env['KEYCLOAK_BOOTSTRAP_ADMIN_USERNAME'] = config['settings']['KEYCLOAK_BOOTSTRAP_ADMIN_USERNAME']
        mapping['KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD'] = '@@SECRET:KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD@@'
    env['ROKORAG_SECRET_ENV'] = json.dumps(mapping)
    node = docker.run('info', '--format', '{{.Swarm.NodeID}}').strip()
    command = ['service', 'create', '--detach', '--name', name, '--restart-condition', 'none',
               '--constraint', 'node.id==' + node, '--entrypoint', '/bin/sleep']
    for key, value in env.items():
        command += ['--env', key + '=' + value]
    for network in task.get('Networks', []):
        command += ['--network', network['Target']]
    for secret in mounts:
        file = secret['File']
        command += ['--secret', f"source={secret['SecretName']},target={file['Name']},uid={file['UID']},gid={file['GID']},mode={file['Mode']:o}"]
    for item in container.get('Configs', []):
        file = item['File']
        command += ['--config', f"source={item['ConfigName']},target={file['Name']},mode={file['Mode']:o}"]
    # Carry only read-only certificate mounts; never mount host control sockets.
    for mount in container.get('Mounts', []):
        if mount.get('ReadOnly') and ('cert' in mount['Target'] or 'trust' in mount['Target']):
            command += ['--mount', f"type={mount['Type']},source={mount['Source']},target={mount['Target']},readonly"]
    command += [container['Image'], '300']
    created = False
    try:
        docker.run(*command)
        created = True
        for _ in range(90):
            ids = docker.run('ps', '-q', '--filter', 'label=com.docker.swarm.service.name=' + name,
                             '--filter', 'status=running').split()
            if len(ids) == 1:
                break
            time.sleep(1)
        else:
            raise ValueError('Identity maintenance task did not start.')
        result = json.loads(docker.run('exec', '-i', ids[0], '/usr/local/bin/rokorag-secret-entrypoint',
            '/app/.venv/bin/python', '-m', 'console.services.identity_maintenance',
            input=json.dumps({'action': action, 'values': values or {}, 'credential': credential or {}})))
        if result.get('status') == 'error':
            # The container reports a fixed stage, never exception text.
            stage = result.get('stage')
            raise MaintenanceError(stage if isinstance(stage, str) and re.fullmatch(r'[a-z_-]{1,32}', stage)
                                   else 'unknown')
        return result
    finally:
        if created:
            docker.run('service', 'rm', name)


def rotate(docker, config, root, state, *, bootstrap=False, recovery=None):
    cleanup_generation(docker, config, root, state)
    if 'pending' not in state:
        state['pending'] = {'client_id': 'rokorag-host-maintenance-' + uuid4().hex,
                            'client_secret': secrets.token_urlsafe(48), 'created_at': time.time()}
        save(root, state)
    old = state.get('active')
    candidate = state['pending']
    job(docker, config, 'create-client', candidate, recovery or old, bootstrap=bootstrap)
    job(docker, config, 'verify', credential=candidate)
    state['active'] = candidate
    state.pop('pending')
    if old:
        state['retiring'] = old['client_id']
    state['revoked'] = False
    save(root, state)
    cleanup_generation(docker, config, root, state)


def cleanup_generation(docker, config, root, state):
    if state.get('retiring'):
        job(docker, config, 'delete-client', {'client_id': state['retiring']}, state['active'])
        state.pop('retiring')
        save(root, state)


def call(docker, config, action, values=None):
    with locked(config) as root:
        state = read(root)
        if state.get('revoked'):
            raise RevokedError()
        credential = state.get('active')
        return job(docker, config, action, values, credential, bootstrap=not credential)


def recover(docker, config, credential):
    with locked(config) as root:
        state = read(root)
        try:
            result = job(docker, config, 'recover-advanced', credential=credential)
            rotate(docker, config, root, state, recovery=credential)
            return result
        finally:
            job(docker, config, 'delete-recovery', {'client_id': credential['client_id']}, credential)


def audit(config, action, outcome, reason, target=''):
    """Best-effort lifecycle evidence; Native audit is optional on some installs."""
    if not config.get('native_pairing'):
        return
    try:
        from scripts.deployment.host_audit import record
        from shared.audit_context import AuditContext
        record(config, AuditContext.system(), action, outcome, reason, target, required=False)
    except Exception:
        pass


def initialize(docker, config):
    with locked(config) as root:
        state = read(root)
        if state.get('revoked'):
            raise RevokedError()
        if not state.get('active'):
            if not state.get('bootstrap_id'):
                result = job(docker, config, 'bootstrap-id', bootstrap=True)
                state.update(bootstrap_id=result['user_id'], not_before=time.time())
                save(root, state)
            # Realm and browser clients must exist before realm-specific grants.
            job(docker, config, 'prepare', bootstrap=True)
            rotate(docker, config, root, state, bootstrap=True)
            audit(config, 'identity.credential.create', 'succeeded', 'PROVISIONED')
        elif state.get('pending') or time.time() - state['active']['created_at'] >= 90 * 86400:
            rotate(docker, config, root, state)
            audit(config, 'identity.credential.rotate', 'succeeded', 'DEPLOYMENT_MAINTENANCE')
        cleanup_generation(docker, config, root, state)
        # Realm policy and the browser flow are checked on every deployment. They
        # cannot live only in the credential path: an installation whose migration
        # already recorded its marker would never be revisited, which is how a
        # broken sign-in flow survived a redeploy.
        job(docker, config, 'policy', credential=state['active'])
        job(docker, config, 'personal-clients', credential=state['active'])


def retire(docker, config):
    with locked(config) as root:
        state = read(root)
        if state.get('retired') or state.get('revoked') or not state.get('active'):
            return
        result = job(docker, config, 'retire', {'bootstrap_id': state['bootstrap_id'],
                    'not_before': state['not_before'],
                    'public_url': config.get('settings', {}).get('KEYCLOAK_PUBLIC_URL', '')}, state['active'])
        if result['status'] != 'retired':
            return
        # Remove live references before destroying the Swarm secret. Future render
        # also consults this durable marker; a crash cannot recreate the account.
        if not state.get('account_deleted'):
            state['account_deleted'] = True
            save(root, state)
        # Prove the bootstrap password is dead while admin-cli can still attempt a
        # password grant. Hardening the client afterwards would make the check vacuous.
        if not state.get('bootstrap_denied'):
            if job(docker, config, 'bootstrap-denied', bootstrap=True) != {'status': 'denied'}:
                raise ValueError('Bootstrap retirement could not be verified.')
            state['bootstrap_denied'] = True
            save(root, state)
        if not state.get('admin_cli_hardened'):
            job(docker, config, 'harden-admin-cli', credential=state['active'])
            state['admin_cli_hardened'] = True
            save(root, state)
        for service, prefix in (('console', 'KEYCLOAK_'), ('keycloak', 'KC_')):
            name = config['stack'] + '_' + service
            spec = json.loads(docker.run('service', 'inspect', name))[0]['Spec']['TaskTemplate']['ContainerSpec']
            env = dict(v.split('=', 1) for v in spec.get('Env', []))
            mapping = json.loads(env.get('ROKORAG_SECRET_ENV', '{}'))
            mapping.pop(prefix + 'BOOTSTRAP_ADMIN_PASSWORD', None)
            args = ['service', 'update', '--detach', '--env-rm', prefix + 'BOOTSTRAP_ADMIN_USERNAME',
                    '--env-rm', prefix + 'BOOTSTRAP_ADMIN_PASSWORD', '--env-add', 'ROKORAG_SECRET_ENV=' + json.dumps(mapping)]
            for secret in spec.get('Secrets', []):
                if secret['File']['Name'] == 'KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD':
                    args += ['--secret-rm', secret['SecretName']]
            docker.run(*args, name)
        from scripts.deployment import docker_operations as ops
        ops.wait_services(docker, [config['stack'] + '_console', config['stack'] + '_keycloak'], 180)
        metadata = config.get('secrets', {}).get('KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD')
        if metadata and docker.inspect('secret', metadata['name']):
            docker.run('secret', 'rm', metadata['name'])
        state['retired'] = True
        save(root, state)
        audit(config, 'identity.bootstrap.retire', 'succeeded', 'VERIFIED',
              'bootstrap-administrator')


def timer_name(config):
    return 'rokorag-' + config['stack'] + '-identity-retirement'


def timer_wanted(state):
    """Retirement is finished or maintenance is off: nothing is left to poll."""
    return not (state.get('retired') or state.get('revoked'))


def verify_unit(name, text):
    with tempfile.TemporaryDirectory(prefix='rokorag-systemd-') as temporary:
        candidate = Path(temporary) / name
        write(candidate, text, 0o644)
        result = subprocess.run(['systemd-analyze', 'verify', str(candidate)],
                                capture_output=True, text=True)
        if result.returncode:
            details = (result.stderr or result.stdout).strip()
            raise ValueError('Identity retirement unit validation failed: ' + details)


UNIT_DIRECTORY = Path('/etc/systemd/system')


def stop_timer(name):
    timer = name + '.timer'
    state = subprocess.run(['systemctl', 'show', '--property=LoadState', '--value', timer],
                           check=True, capture_output=True, text=True).stdout.strip()
    if state != 'not-found':
        subprocess.run(['systemctl', 'disable', '--now', timer], check=True)
    changed = False
    for unit in (name + '.timer', name + '.service'):
        try:
            (UNIT_DIRECTORY / unit).unlink()
        except FileNotFoundError:
            continue
        changed = True
    if changed:
        subprocess.run(['systemctl', 'daemon-reload'], check=True)


def timer_units(executable, script, settings):
    """Fixed systemd text: no credentials and no arbitrary command from Console."""
    parts = [str(executable), str(script), 'identity-recovery', '--config', str(settings), '--retire-pending']
    if any(any(c in p for c in '\n\r%"\\') for p in parts):
        raise ValueError('Unsupported systemd command path.')
    unit = ('[Unit]\nDescription=RokoRAG bootstrap retirement\nAfter=docker.service\n'
            '[Service]\nType=oneshot\nUMask=0077\nNoNewPrivileges=true\nPrivateTmp=true\n'
            'ExecStart=' + ' '.join('"' + p + '"' for p in parts) + '\n')
    timer = ('[Unit]\nDescription=Check pending RokoRAG bootstrap retirement\n'
             '[Timer]\nOnBootSec=30\nOnUnitInactiveSec=30\n[Install]\nWantedBy=timers.target\n')
    return {'.service': unit, '.timer': timer}


def install_timer(config, settings):
    """No credentials or arbitrary shell command in the service definition."""
    if not sys.platform.startswith('linux'):
        raise ValueError('Identity retirement timer requires the Linux deployment host.')
    if os.geteuid() != 0:
        raise ValueError('Install the identity retirement timer as root on the Linux Docker host.')
    root = directory(config)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(root, 0o700)
    name = timer_name(config)
    if not timer_wanted(read(root)):
        stop_timer(name)
        return
    # Preserve the venv executable path: resolving its symlink would run the base
    # interpreter without the application's dependencies on Linux.
    script = service_code_root() / 'scripts/deploy.py'
    units = timer_units(Path(sys.executable).absolute(), script, Path(settings).resolve())
    paths = {UNIT_DIRECTORY / (name + suffix): text for suffix, text in units.items()}
    for path, text in paths.items():
        verify_unit(path.name, text)
    changed = any(not path.is_file() or path.read_text() != text for path, text in paths.items())
    if changed:
        for path, text in paths.items():
            write(path, text, 0o644)
        subprocess.run(['systemctl', 'daemon-reload'], check=True)
    timer = name + '.timer'
    if subprocess.run(['systemctl', 'is-enabled', '--quiet', timer]).returncode:
        if not changed:
            # An earlier run may have written the files before reload failed.
            subprocess.run(['systemctl', 'daemon-reload'], check=True)
        subprocess.run(['systemctl', 'enable', '--now', timer], check=True)
    elif subprocess.run(['systemctl', 'is-active', '--quiet', timer]).returncode:
        subprocess.run(['systemctl', 'start', timer], check=True)


def generations(state):
    """Every credential generation the host may still be holding.

    A retiring (previous) generation is deleted first, while a live credential
    still exists to authorize the removal.
    """
    found = []
    retiring = state.get('retiring')
    if retiring:
        found.append(('retiring', retiring))
    found += [(key, state[key]['client_id']) for key in ('pending', 'active') if state.get(key)]
    return found


def command(docker, config, action, settings=None):
    if action == 'retire':
        retire(docker, config)
        if read(directory(config)).get('retired'):
            if settings:
                from scripts.deployment import docker_operations as ops
                config.get('secrets', {}).pop('KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD', None)
                ops.save_state(ops.state_path(Path(settings)), config)
            stop_timer(timer_name(config))
        return
    with locked(config) as root:
        state = read(root)
        if action == 'status':
            print(json.dumps({'active_generation': (state.get('active') or {}).get('client_id'),
                'credential_age_days': int((time.time() - state['active']['created_at']) / 86400) if state.get('active') else None,
                'retired': state.get('retired', False), 'revoked': state.get('revoked', False),
                'bootstrap_id': state.get('bootstrap_id'),
                'retirement_evidence': [name for name in
                                        ('account_deleted', 'bootstrap_denied', 'admin_cli_hardened')
                                        if state.get(name)],
                'pending_generation': bool(state.get('pending')),
                'cleanup_pending': bool(state.get('pending') or state.get('retiring')
                                        or state.get('account_deleted') and not state.get('retired'))}))
        elif action == 'rotate':
            if not state.get('active') or state.get('revoked'):
                raise ValueError('No active maintenance credential; use offline recovery.')
            rotate(docker, config, root, state)
            audit(config, 'identity.credential.rotate', 'succeeded', 'OPERATOR_REQUESTED')
        elif action == 'revoke':
            # Every generation must go: an interrupted rotation can leave a pending
            # client with its secret in state.json and a retiring client still enabled.
            authority = state.get('active')
            if generations(state) and not authority:
                raise ValueError('No active maintenance credential; use offline recovery. Unresolved generations were preserved.')
            for key, target in generations(state):
                try:
                    job(docker, config, 'delete-client', {'client_id': target}, authority)
                except ValueError as error:
                    raise ValueError('Credential revocation could not be confirmed; unresolved generations were preserved. '
                                     'Retry, or use offline recovery if active authentication is unavailable.') from error
                state.pop(key, None)
                save(root, state)
            state['revoked'] = True
            save(root, state)
            stop_timer(timer_name(config))
            audit(config, 'identity.credential.revoke', 'succeeded', 'OPERATOR_REQUESTED')
            print('Identity maintenance revoked. Human sign-in remains available. '
                  'Use offline host recovery to restore maintenance.')
