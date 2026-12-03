"""Run administrator setup and Claude reconciliation against the installation's realm.

initialize persists a maintenance client under the deployment ACL.
reconcile_claude uses the live Console image and reads the saved credential.
Both run short-lived containers and send credentials only on stdin.
"""
import json
from pathlib import Path
import secrets
import subprocess
import time
from uuid import uuid4

from scripts.setup.administrator import configure_administrator
from shared.native_enrollment import atomic_write


def reconcile_claude(config, state):
    """Return ready or waiting using the owned running Console's image and private mounts."""
    path = state / 'identity-maintenance/state.json'
    if not path.is_file():
        raise ValueError('Windows identity maintenance is not configured. Apply the deployment first.')
    saved = json.loads(path.read_text())
    if saved.get('revoked') or not saved.get('active'):
        raise ValueError('Windows identity maintenance is unavailable. Check deployment identity setup.')
    session = config['stack']
    wsl = ['wslc', '--session', session]
    try:
        # A local session check should complete quickly even when a deployment is stopping.
        console = json.loads(subprocess.run([*wsl, 'inspect', session + '-console'],
                             check=True, capture_output=True, text=True, timeout=10).stdout)[0]
    except (subprocess.SubprocessError, ValueError, IndexError):
        raise ValueError('Start the Windows deployment before reconciling Claude sign-in.') from None
    container = console['Config']
    labels = container['Labels']
    if not console['State']['Running'] or labels.get('rokorag.installation') != session or labels.get('rokorag.service') != 'console':
        raise ValueError('The Windows deployment Console is not running.')
    env = dict(entry.split('=', 1) for entry in container['Env'])
    if (env.get('MCP_ENABLED'), env.get('MCP_CLAUDE_ENABLED'), env.get('MCP_IDENTITY_MODE')) != ('true', 'true', 'native_single_user'):
        raise ValueError('Enable Personal Claude in the Windows deployment first.')
    mapping = json.loads(env['ROKORAG_SECRET_ENV'])
    args = [*wsl, 'run', '--rm', '-i', '--network', session + '-rokorag']
    for key in ('APP_ENV', 'KEYCLOAK_URL', 'CONSOLE_PUBLIC_URL', 'ROKORAG_DIRECT_ORIGIN', 'OAUTH2_PROXY_PUBLIC_URL', 'BIFROST_PUBLIC_URL'):
        if key in env:
            args.extend(['-e', f'{key}={env[key]}'])
    args.extend(['-e', 'ROKORAG_SECRET_ENV=' + json.dumps({key: mapping[key] for key in
                 ('DATABASE_URL', 'CONSOLE_OIDC_CLIENT_SECRET')})])
    for name in ('POSTGRES_PASSWORD', 'CONSOLE_OIDC_CLIENT_SECRET'):
        source = state / 'secrets' / name
        if not source.is_file():
            raise ValueError(f'The deployment is missing its {name} secret mount.')
        args.extend(['-v', f'{source}:/run/secrets/{name}:ro'])
    # Run the host's deployment logic with the live image's database and Keycloak
    # clients so the repair also works before the next Console image rollout.
    program = Path(__file__).with_name('windows_personal_signin.py').read_text(encoding='utf-8')
    args.extend(['--entrypoint', '/usr/local/bin/rokorag-secret-entrypoint', console['Image'],
                 '/app/.venv/bin/python', '-c', program])
    try:
        # Provisioning can take several Keycloak API calls on a cold service.
        result = subprocess.run(args, input=json.dumps(saved['active']), capture_output=True,
                                text=True, check=True, timeout=60)
        status = json.loads(result.stdout)['status']
    except (subprocess.SubprocessError, ValueError, KeyError):
        raise ValueError('Claude sign-in reconciliation could not run. Check the identity services.') from None
    if status not in ('ready', 'waiting'):
        raise ValueError('Claude sign-in provisioning failed. Check Keycloak and PostgreSQL, then retry.')
    return status


def initialize(config, state, stack, administrator=None):
    """Prepare the realm, verify a resumable maintenance client and guide first sign-in."""
    console = stack['services']['console']
    path = state / 'identity-maintenance/state.json'
    saved = json.loads(path.read_text()) if path.exists() else {}
    if saved.get('revoked'):
        raise ValueError('Identity maintenance was revoked.')

    def job(action, values=None, credential=None, *, bootstrap=False):
        """Return the maintenance response for one fixed action using a disposable job."""
        env = dict(console['environment'])
        mounts = [m for m in console['volumes'] if m.get('read_only') and
                  m['target'].startswith(('/run/configs/', '/run/secrets/', '/run/rokorag-ca'))]
        if bootstrap:
            source = next(m for m in stack['services']['keycloak']['volumes']
                          if m['target'] == '/run/secrets/KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD')
            mounts.append(source)
            env['KEYCLOAK_BOOTSTRAP_ADMIN_USERNAME'] = config['settings']['KEYCLOAK_BOOTSTRAP_ADMIN_USERNAME']
            mapping = json.loads(env.get('ROKORAG_SECRET_ENV', '{}'))
            mapping['KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD'] = '@@SECRET:KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD@@'
            env['ROKORAG_SECRET_ENV'] = json.dumps(mapping)
        args = ['wslc', '--session', config['stack'], 'run', '--rm', '-i',
                '--network', config['stack'] + '-rokorag']
        for key, value in env.items():
            args.extend(['-e', key + '=' + value])
        for mount in mounts:
            args.extend(['-v', f"{mount['source']}:{mount['target']}:ro"])
        args.extend(['--entrypoint', '/usr/local/bin/rokorag-secret-entrypoint', console['image'],
                     '/app/.venv/bin/python', '-m', 'console.services.identity_maintenance'])
        result = subprocess.run(args, input=json.dumps(dict(action=action, values=values or {},
                                                            credential=credential or {})),
                                text=True, capture_output=True)
        if result.returncode:
            raise ValueError(f'Identity maintenance failed during {action}.')
        response = json.loads(result.stdout)
        if response.get('status') == 'error':
            raise ValueError(f'Identity maintenance failed during {action}.')
        return response

    previously_configured = bool(saved.get('active'))
    if not previously_configured:
        if 'bootstrap_id' not in saved:
            result = job('bootstrap-id', bootstrap=True)
            saved.update(bootstrap_id=result['user_id'], not_before=time.time())
            atomic_write(path, json.dumps(saved))
        job('prepare', bootstrap=True)
        if 'pending' not in saved:
            saved['pending'] = dict(client_id='rokorag-host-maintenance-' + uuid4().hex,
                                    client_secret=secrets.token_urlsafe(48), created_at=time.time())
            atomic_write(path, json.dumps(saved))
        job('create-client', saved['pending'], bootstrap=True)
        job('verify', credential=saved['pending'])
        saved['active'] = saved.pop('pending')
        atomic_write(path, json.dumps(saved))
    origin = console['environment']['CONSOLE_PUBLIC_URL']
    origin_file = path.parent / 'public-origin'
    saved_origin = origin_file.read_text() if origin_file.exists() else None
    restoring = administrator and administrator.get('restoring')
    reconcile_origin = previously_configured and saved_origin != origin and (
        saved_origin is not None or config['ingress']['mode'] == 'acme')
    if restoring or reconcile_origin:
        # A hostname change, including rollback after a partially applied change,
        # must reconcile Keycloak redirect URIs before the Console verifies sign-in.
        atomic_write(origin_file, 'pending')
        job('prepare' if restoring else 'ingress', credential=saved['active'])
        job('verify', credential=saved['active'])
    if restoring or saved_origin != origin:
        atomic_write(origin_file, origin)
    job('policy', credential=saved['active'])
    if administrator is None:
        configure_administrator(config, lambda action, values: job(action, values, saved['active']))
        return
    current = job('status', credential=saved['active'])
    if current['status'] in ('complete', 'awaiting_login_verification'):
        return
    if current['status'] != 'required' or current.get('identity_mode') not in (None, 'local'):
        raise ValueError('Existing identity setup requires manual recovery. Setup will preserve its accounts.')
    if not restoring and current.get('identity_mode') is None:
        named = job('instance-name', {'name': administrator.get('instance_name')}, saved['active'])
        if named.get('status') != 'instance_name' or not named.get('name'):
            raise ValueError('The RokoRAG instance name could not be saved.')
    values = {key: administrator.get(key) for key in ('username', 'email', 'password')}
    if not all(isinstance(value, str) and value for value in values.values()):
        raise ValueError('Enter the initial administrator details in Windows Setup.')
    if job('create', values, saved['active'])['status'] not in ('complete', 'awaiting_login_verification'):
        raise ValueError('Could not verify the initial administrator account.')
