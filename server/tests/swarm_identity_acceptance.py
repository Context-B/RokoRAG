# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC
"""Disposable single-node Swarm acceptance for the identity maintenance workflow.

This is the check the security review calls "validate the host workflow in an
isolated Swarm installation". It is opt-in and only ever touches resources it
creates itself: every name is prefixed with an isolated stack name and removed
in a finally block.

Prerequisites (an active single-node Swarm, and locally built images):

    ROKORAG_ACCEPTANCE_CONSOLE_IMAGE=<image with console/services/identity_maintenance.py>
    ROKORAG_ACCEPTANCE_KEYCLOAK_IMAGE=<the repository's keycloak image>
    python -m tests.swarm_identity_acceptance

The Keycloak image must be the repository's: only that image carries the secret
entrypoint that expands the @@SECRET:@@ mapping. The upstream image rejects
KC_BOOTSTRAP_ADMIN_USERNAME without a literal password.

Prints one JSON line per check. Never prints a credential, token or password.
"""
import json
import os
import pathlib
import secrets
import socket
import subprocess
import sys
import time
import uuid
from urllib.parse import urlencode

SERVER = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER))

from console.services.identity_bootstrap_service import KeycloakAdminClient  # noqa: E402
from scripts.deployment.identity_maintenance import job  # noqa: E402

STACK = 'idptest'
NET = STACK + '_swarm'
APP_IMAGE = os.environ.get('ROKORAG_ACCEPTANCE_CONSOLE_IMAGE', '')
KC_IMAGE = os.environ.get('ROKORAG_ACCEPTANCE_KEYCLOAK_IMAGE', '')
MIGRATIONS = SERVER / 'deployment/sql/migrations/admin'
BOOTSTRAP_USER = 'acceptance-bootstrap'
BOOTSTRAP_PASSWORD = 'acceptance-' + secrets.token_urlsafe(18)
PG_PASSWORD = 'acceptance-' + secrets.token_urlsafe(18)
CONSOLE_SECRET = 'acceptance-' + secrets.token_urlsafe(36)
with socket.socket() as probe:
    probe.bind(('127.0.0.1', 0))
    PORT = probe.getsockname()[1]
BASE = f'http://127.0.0.1:{PORT}/identity'


def emit(check, **values):
    print(json.dumps({'check': check, **values}, sort_keys=True), flush=True)


def sh(*args, stdin=None):
    return subprocess.run(['docker', *args], input=stdin, capture_output=True, text=True)


def run(*args, stdin=None, check=True):
    result = sh(*args, stdin=stdin)
    if check and result.returncode:
        raise RuntimeError('docker ' + ' '.join(args[:2]) + ' failed: '
                           + (result.stderr or '').strip()[:300])
    return (result.stdout or '').strip()


def psql(sql):
    return run('exec', '-i', STACK + '-db', 'psql', '-v', 'ON_ERROR_STOP=1', '-U', 'postgres',
               '-d', 'rokorag', stdin=sql)


class Docker:
    """Matches the surface identity_maintenance.job() uses; records created specs."""

    def __init__(self):
        self.created = []

    def run(self, *args, input=None, check=True):
        if args[:2] == ('service', 'create'):
            self.created.append(args)
        return run(*args, stdin=input, check=check)

    def inspect(self, kind, name):
        return sh('inspect', kind, name).returncode == 0


def bring_up():
    for name in (STACK + '_console', STACK + '_keycloak'):
        sh('service', 'rm', name)
    sh('rm', '-f', STACK + '-db')
    sh('volume', 'rm', STACK + '-pgdata')
    sh('network', 'rm', NET)
    run('network', 'create', '--driver', 'overlay', '--attachable', NET)
    run('volume', 'create', STACK + '-pgdata')
    run('run', '-d', '--name', STACK + '-db', '--network', NET, '--network-alias', 'postgres',
        '-e', 'POSTGRES_PASSWORD=' + PG_PASSWORD, '-e', 'POSTGRES_DB=rokorag',
        '-v', STACK + '-pgdata:/var/lib/postgresql/data', 'postgres:16-alpine')
    for _ in range(60):
        if 'accepting' in run('exec', STACK + '-db', 'pg_isready', '-U', 'postgres', check=False):
            break
        time.sleep(2)
    else:
        raise RuntimeError('PostgreSQL did not become ready')
    for path in sorted(MIGRATIONS.glob('*.sql')):
        psql(path.read_text(encoding='utf-8').split('-- migrate:down')[0])
    psql('CREATE SCHEMA IF NOT EXISTS keycloak;')
    emit('migrations_applied', count=len(list(MIGRATIONS.glob('*.sql'))))
    for secret, value in ((STACK + '_POSTGRES_PASSWORD', PG_PASSWORD),
                          (STACK + '_KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD', BOOTSTRAP_PASSWORD),
                          (STACK + '_CONSOLE_OIDC_CLIENT_SECRET', CONSOLE_SECRET)):
        sh('secret', 'rm', secret)
        run('secret', 'create', secret, '-', stdin=value)
    kc_map = {'KC_DB_PASSWORD': '@@SECRET:POSTGRES_PASSWORD@@',
              'KC_BOOTSTRAP_ADMIN_PASSWORD': '@@SECRET:KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD@@'}
    run('service', 'create', '--name', STACK + '_keycloak', '--network', NET,
        '--secret', 'source=' + STACK + '_POSTGRES_PASSWORD,target=POSTGRES_PASSWORD',
        '--secret', 'source=' + STACK + '_KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD,target=KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD',
        '-e', 'KC_DB=postgres', '-e', 'KC_DB_URL=jdbc:postgresql://postgres:5432/rokorag',
        '-e', 'KC_DB_SCHEMA=keycloak', '-e', 'KC_DB_USERNAME=postgres',
        '-e', 'KC_BOOTSTRAP_ADMIN_USERNAME=' + BOOTSTRAP_USER,
        '-e', 'ROKORAG_SECRET_ENV=' + json.dumps(kc_map),
        '-p', f'published={PORT},target=8080', '--label', 'rokorag.acceptance=idp',
        KC_IMAGE, 'start-dev', '--http-relative-path=/identity')
    for _ in range(150):
        try:
            import httpx
            if httpx.get(BASE + '/realms/master/.well-known/openid-configuration', timeout=3).status_code == 200:
                break
        except Exception:
            pass
        time.sleep(2)
    else:
        emit('keycloak_failed', tasks=run('service', 'ps', '--format', '{{.CurrentState}} {{.Error}}',
                                          STACK + '_keycloak', check=False))
        raise RuntimeError('Keycloak service did not become reachable')
    emit('keycloak_service_ready')


def console_service():
    gateway = BASE.replace(f'127.0.0.1:{PORT}', STACK + '_keycloak:8080')
    console_map = {
        'DATABASE_URL': 'postgresql://postgres:@@SECRET:POSTGRES_PASSWORD@@@postgres:5432/rokorag',
        'CONSOLE_OIDC_CLIENT_SECRET': '@@SECRET:CONSOLE_OIDC_CLIENT_SECRET@@',
    }
    # Production shape: the Console service receives NO administrator credential.
    run('service', 'create', '--name', STACK + '_console', '--network', NET,
        '--secret', 'source=' + STACK + '_POSTGRES_PASSWORD,target=POSTGRES_PASSWORD',
        '--secret', 'source=' + STACK + '_CONSOLE_OIDC_CLIENT_SECRET,target=CONSOLE_OIDC_CLIENT_SECRET',
        '-e', 'KEYCLOAK_URL=' + gateway, '-e', 'KEYCLOAK_PUBLIC_URL=' + gateway,
        '-e', 'CONSOLE_PUBLIC_URL=http://console.invalid',
        '-e', 'OAUTH2_PROXY_PUBLIC_URL=http://gateway.invalid',
        '-e', 'BIFROST_PUBLIC_URL=http://bifrost.invalid',
        '-e', 'ROKORAG_SECRET_ENV=' + json.dumps(console_map),
        '--label', 'rokorag.acceptance=idp', '--entrypoint', '/bin/sleep', APP_IMAGE, '3600')
    for _ in range(90):
        if run('ps', '-q', '--filter', 'label=com.docker.swarm.service.name=' + STACK + '_console',
               '--filter', 'status=running'):
            break
        time.sleep(2)
    else:
        raise RuntimeError('Console service did not start')
    spec = json.loads(run('service', 'inspect', STACK + '_console'))[0]['Spec']['TaskTemplate']['ContainerSpec']
    env = dict(v.split('=', 1) for v in spec.get('Env', []))
    emit('console_service_shape', bootstrap_credential_absent=not any('BOOTSTRAP' in k for k in env),
         mounted=sorted(s['File']['Name'] for s in spec.get('Secrets', [])),
         secret_mapping_keys=sorted(json.loads(env['ROKORAG_SECRET_ENV'])))


def acceptance():
    if not APP_IMAGE or not KC_IMAGE or sh('image', 'inspect', APP_IMAGE).returncode \
            or sh('image', 'inspect', KC_IMAGE).returncode:
        raise RuntimeError('Set ROKORAG_ACCEPTANCE_CONSOLE_IMAGE and ROKORAG_ACCEPTANCE_KEYCLOAK_IMAGE '
                           'to locally built images before running this acceptance.')
    bring_up()
    console_service()
    config = {'stack': STACK, 'settings': {
        'KEYCLOAK_BOOTSTRAP_ADMIN_USERNAME': BOOTSTRAP_USER, 'KEYCLOAK_PUBLIC_URL': BASE}}
    docker = Docker()
    admin = KeycloakAdminClient(BASE, BOOTSTRAP_USER, BOOTSTRAP_PASSWORD)

    bootstrap = job(docker, config, 'bootstrap-id', bootstrap=True)
    emit('bootstrap_id_located', found=bool(bootstrap.get('user_id')))
    job(docker, config, 'prepare', bootstrap=True)
    emit('realm_prepared')

    credential = {'client_id': 'rokorag-host-maintenance-' + uuid.uuid4().hex,
                  'client_secret': 'acceptance-' + secrets.token_urlsafe(36), 'created_at': time.time()}
    # Mirrors rotate(): the new client is created with bootstrap access, then every
    # later action authenticates as the maintenance credential itself.
    job(docker, config, 'create-client', credential, bootstrap=True)
    job(docker, config, 'verify', credential=credential)
    job(docker, config, 'policy', credential=credential)
    emit('credential_created_and_verified_on_swarm')

    leaked = [i for i, args in enumerate(docker.created) if credential['client_secret'] in json.dumps(args)]
    emit('credential_absent_from_service_specs', job_services_created=len(docker.created), leaked=leaked)
    for name in ('rokorag', 'master'):
        _, realm = admin._request('GET', '/admin/realms/' + name, expected={200})
        emit(name + '_realm_policy', passwordPolicy=realm.get('passwordPolicy'),
             browserFlow=realm.get('browserFlow'), bruteForceProtected=realm.get('bruteForceProtected'),
             failureFactor=realm.get('failureFactor'),
             ssoSessionIdleTimeout=realm.get('ssoSessionIdleTimeout'),
             ssoSessionMaxLifespan=realm.get('ssoSessionMaxLifespan'))
    # The realm policy is only correct if Keycloak will actually run the resulting
    # browser flow. A flow that demands a second factor before the password branch
    # is refused outright: /auth answers HTTP 400 with an error page. A healthy flow
    # either renders the form or redirects to the login action. Use the client's own
    # registered redirect pattern, or the 400 would just be the redirect-uri check.
    import httpx
    from urllib.parse import urlsplit
    _, console = admin._request('GET', '/admin/realms/rokorag/clients?' +
                                urlencode({'clientId': 'rokorag-console'}), expected={200})
    callback = (console[0].get('redirectUris') or [''])[0].replace('*', 'callback')
    sign_in = httpx.get(BASE + '/realms/rokorag/protocol/openid-connect/auth', params={
        'client_id': 'rokorag-console', 'redirect_uri': callback,
        'response_type': 'code', 'scope': 'openid profile email', 'state': 'x',
        # The Console client requires PKCE; without it Keycloak bounces the error to
        # the callback instead of exercising the browser flow.
        'code_challenge': 'E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM',
        'code_challenge_method': 'S256'}, timeout=20)
    location = sign_in.headers.get('location', '')
    emit('sign_in_accepted', http_status=sign_in.status_code,
         login_action='login-actions' in urlsplit(location).path,
         error_page='kc-error-message' in sign_in.text)
    assert sign_in.status_code != 400 and 'kc-error-message' not in sign_in.text, sign_in.status_code
    assert sign_in.status_code == 200 or 'login-actions' in urlsplit(location).path, location

    # An installation migrated by the older release has the policy marker recorded
    # and an unusable flow. A redeploy with an existing credential triggers no
    # rotation, so only the per-deployment policy step can repair it.
    # The decisive check: the policy must leave a browser flow Keycloak will actually
    # run. A flow that demands a second factor before the password branch is refused
    # outright, which is the HTTP 400 this regression produced.
    exec_path = '/admin/realms/rokorag/authentication/flows/rokorag-local-mfa/executions'
    _, executions = admin._request('GET', exec_path, expected={200})
    kinds = [e.get('providerId') for e in executions]
    emit('password_branch_precedes_totp',
         password_first=kinds.index('auth-username-password-form') < kinds.index('auth-otp-form'),
         otp_required=next(e['requirement'] for e in executions
                           if e.get('providerId') == 'auth-otp-form'))
    assert kinds.index('auth-username-password-form') < kinds.index('auth-otp-form'), kinds
    return docker, admin, config, bootstrap, credential


def retirement(docker, admin, config, bootstrap, credential):
    machine = KeycloakAdminClient(BASE, '', '', client_id=credential['client_id'],
                                  client_secret=credential['client_secret'])
    admin._request('POST', '/admin/realms/rokorag/users', {'username': 'acceptance-human', 'enabled': True,
                         'email': 'human@example.test', 'emailVerified': True}, expected={201})
    subject = admin.identity_administrator_candidate(username='acceptance-human')['id']
    psql("INSERT INTO admin.identity_bootstrap(singleton,status,identity_mode,completed_at,issuer_url,"
         "provider_alias,administrator_claim,administrator_claim_value,initial_identity_subject,"
         "identity_admin_granted_at) VALUES(true,'complete','enterprise_oidc',now(),"
         "'https://enterprise.invalid','enterprise','groups','rag-admins','%s',now())" % subject)
    psql("INSERT INTO admin.identity_retirement_login(singleton,subject,verified_at) "
         "VALUES(true,'%s',now())" % subject)
    values = {'bootstrap_id': bootstrap['user_id'], 'not_before': time.time() - 60, 'public_url': BASE}
    emit('retire_blocked_without_identity_role',
         status=job(docker, config, 'retire', values, credential).get('status'))
    admin.grant_identity_administrator(subject)
    emit('retire_after_verification', status=job(docker, config, 'retire', values, credential).get('status'))
    status, _ = machine._request('GET', '/admin/realms/master/users/' + bootstrap['user_id'],
                                 expected={200, 404})
    emit('bootstrap_account_deleted', http_status=status)
    # Meaningful only because admin-cli can still attempt a password grant here.
    emit('bootstrap_password_denied',
         status=job(docker, config, 'bootstrap-denied', bootstrap=True).get('status'))
    _, before = machine._request('GET', '/admin/realms/master/clients?clientId=admin-cli', expected={200})
    emit('admin_cli_before_hardening', direct_access_grants=[c['directAccessGrantsEnabled'] for c in before])
    job(docker, config, 'harden-admin-cli', credential=credential)
    _, after = machine._request('GET', '/admin/realms/master/clients?clientId=admin-cli', expected={200})
    emit('admin_cli_hardened', direct_access_grants=[c['directAccessGrantsEnabled'] for c in after])
    # Revocation removes the client: prove it behaviourally by asking for a token.
    job(docker, config, 'delete-client', {'client_id': credential['client_id']}, credential)
    import httpx
    gone = httpx.post(BASE + '/realms/master/protocol/openid-connect/token',
                      data={'grant_type': 'client_credentials', 'client_id': credential['client_id'],
                            'client_secret': credential['client_secret']}, timeout=15)
    emit('maintenance_client_removed', token_status=gone.status_code)


if __name__ == '__main__':
    try:
        retirement(*acceptance())
        print('SWARM IDENTITY ACCEPTANCE PASSED', flush=True)
    finally:
        for name in (STACK + '_console', STACK + '_keycloak'):
            sh('service', 'rm', name)
        sh('rm', '-f', STACK + '-db')
        time.sleep(5)
        sh('volume', 'rm', STACK + '-pgdata')
        sh('network', 'rm', NET)
        for secret in (STACK + '_POSTGRES_PASSWORD', STACK + '_KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD',
                       STACK + '_CONSOLE_OIDC_CLIENT_SECRET'):
            sh('secret', 'rm', secret)
        print('teardown complete', flush=True)
