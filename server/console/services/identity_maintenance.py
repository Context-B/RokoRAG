"""Apply deployment-time identity maintenance through execute and the stdin CLI.

Operations reconcile Keycloak through its admin API and can update identity
state in PostgreSQL. The CLI reads credentials through stdin.
"""
import json
import os
import re
import sys
from urllib.parse import quote, urlencode
from urllib.error import HTTPError

import psycopg

from console.services.identity_bootstrap_service import (
    IdentityBootstrapService, IdentityBootstrapError, IDENTITY_ADMIN_ROLE,
)

POLICY_VERSION = '2'
# Verified against the pinned Keycloak image (26.7.2): Keycloak creates a
# '<realm>-realm' client inside master for every other realm, and granting those
# client roles to master's service-account user is what confers administration of
# that realm. 'create-realm' and 'realm-admin' do not exist in this version.
PERMISSIONS = ('manage-realm', 'manage-users', 'manage-clients',
               'manage-identity-providers', 'manage-events', 'view-realm',
               'view-users', 'view-clients', 'view-identity-providers', 'view-events',
               'query-users', 'query-clients', 'query-groups')
# Offered by the pinned image but deliberately withheld: the credential must not
# impersonate a human or widen its own scope.
WITHHELD = ('impersonation',)

# Separate marker so realms that already received the password/TOTP migration do
# not have their authentication-flow customizations re-touched by this change.
HARDENING_VERSION = '1'
# Brute force and explicit session limits. The session values match the Console
# contract documented in docs/configure/administrator-sign-in.md: 30 minutes
# idle, 12 hours total.
# permanentLockout stays false so a locked-out administrator cannot be used to
# deny access to the installation; the wait escalates instead.
REALM_HARDENING = {
    'bruteForceProtected': True,
    'permanentLockout': False,
    'failureFactor': 10,
    'waitIncrementSeconds': 900,
    'maxFailureWaitSeconds': 3600,
    'maxDeltaTimeSeconds': 43200,
    'minimumQuickLoginWaitSeconds': 60,
    'quickLoginCheckMilliSeconds': 1000,
    'ssoSessionIdleTimeout': 1800,
    'ssoSessionMaxLifespan': 43200,
}
# Keycloak's own built-in defaults for the tightened fields. A value equal to one
# of these is not an administrator choice, so it is replaced; any other value is
# an explicit operator decision and is preserved in both directions.
KEYCLOAK_DEFAULTS = {'failureFactor': 30, 'ssoSessionIdleTimeout': 1800, 'ssoSessionMaxLifespan': 36000}
TIGHTEN_WHEN_STRICTER = ('failureFactor', 'ssoSessionIdleTimeout', 'ssoSessionMaxLifespan')


def management_clients(admin):
    clients = {}
    for realm in ('master', 'rokorag'):
        _, found = admin._request('GET', '/admin/realms/master/clients?' +
                                  urlencode({'clientId': realm + '-realm'}), expected={200})
        if len(found) != 1:
            raise IdentityBootstrapError('Realm management permissions unavailable.')
        clients[realm] = found[0]['id']
    return clients


def _flow_executions(admin, path, alias):
    return admin._request('GET', path + '/authentication/flows/' + alias + '/executions',
                          expected={200})[1]


def _password_precedes_totp(executions):
    kinds = [e.get('providerId') for e in executions]
    return ('auth-username-password-form' in kinds and 'auth-otp-form' in kinds
            and kinds.index('auth-username-password-form') < kinds.index('auth-otp-form'))


def order_password_before_totp(admin, path, alias):
    """Keycloak moves an execution to the front of its flow when its requirement
    becomes REQUIRED. If that leaves the second factor ahead of the username and
    password branch, Keycloak refuses to run the flow at all: every sign-in returns
    HTTP 400 with an error page instead of a login form. Restore the order."""
    for _ in range(len(_flow_executions(admin, path, alias)) + 1):
        executions = _flow_executions(admin, path, alias)
        if _password_precedes_totp(executions):
            return executions
        password = next(e for e in executions
                        if e.get('providerId') == 'auth-username-password-form')
        admin._request('POST', path + '/authentication/executions/' + password['id']
                       + '/raise-priority', expected={204})
    raise IdentityBootstrapError('Local sign-in flow could not be ordered; '
                                 'the password branch must precede the TOTP branch.')


def repair_applied_flow(admin, realm, current):
    """An installation migrated by the earlier version of this migration can be left
    with an unusable flow and its version marker already recorded, so the migration
    would otherwise skip it forever. Repair the order without re-touching anything
    else the administrator may have customized."""
    alias = 'rokorag-local-mfa'
    if current.get('browserFlow') != alias:
        return False
    path = '/admin/realms/' + realm
    try:
        executions = _flow_executions(admin, path, alias)
    except IdentityBootstrapError:
        return False
    kinds = [e.get('providerId') for e in executions]
    if 'auth-otp-form' not in kinds or 'auth-username-password-form' not in kinds:
        return False
    if _password_precedes_totp(executions):
        return False
    order_password_before_totp(admin, path, alias)
    return True


def configure_policy(admin, *, require_totp=True):
    """Apply local sign-in policy using a Keycloak admin client and return no value.

    Already migrated realms still receive sign-in flow repairs and removal
    of the retired enrollment theme. Disabling TOTP is unsupported.
    """
    if not require_totp:
        raise ValueError('Local password authentication must require TOTP, including enterprise installations.')
    for realm in ('rokorag', 'master'):
        path = '/admin/realms/' + realm
        status, current = admin._request('GET', path, expected={200, 404})
        if status == 404:
            continue
        attributes = dict(current.get('attributes') or {})
        previous = attributes.get('rokorag.local-policy-version')
        if realm == 'rokorag' and current.get('loginTheme') == 'rokorag':
            admin._request('PUT', path, {'loginTheme': ''}, expected={204})
        if attributes.get('rokorag.local-policy-version') == POLICY_VERSION:
            if require_totp:
                repair_applied_flow(admin, realm, current)
            continue
        # Version 1 may have skipped MFA in enterprise mode. Already migrated
        # local flows retain operator customizations; repair only the known order bug.
        if previous == '1' and current.get('browserFlow') == 'rokorag-local-mfa':
            repair_applied_flow(admin, realm, current)
            attributes['rokorag.local-policy-version'] = POLICY_VERSION
            admin._request('PUT', path, {'attributes': attributes}, expected={204})
            continue
        policy = current.get('passwordPolicy') or ''
        lengths = re.findall(r'\blength\((\d+)\)', policy)
        if not lengths:
            policy = (policy + ' and ' if policy else '') + 'length(14)'
        elif min(map(int, lengths)) < 14:
            policy = re.sub(r'\blength\((\d+)\)', lambda m: f'length({max(14, int(m[1]))})', policy)
        update = {} if previous == '1' else {'passwordPolicy': policy}
        if previous == '1':
            policy = current.get('passwordPolicy') or ''
        alias = 'rokorag-local-mfa'
        if require_totp:
            # Copy the effective flow, preserving upstream authentication branches.
            # 'rokorag-advanced-browser' only exists once advanced administration has
            # been configured, so fall back to the realm's current flow instead of
            # failing the whole migration on a fresh installation.
            _, flows = admin._request('GET', path + '/authentication/flows', expected={200})
            known = {f['alias'] for f in flows}
            candidates = [current.get('browserFlow') or 'browser']
            if realm == 'master' and current.get('browserFlow', 'browser') == 'browser':
                candidates.insert(0, 'rokorag-advanced-browser')
            original = next((name for name in candidates if name in known), None)
            if original is None:
                raise IdentityBootstrapError('No browser authentication flow to copy.')
            if alias not in known:
                admin._request('POST', path + '/authentication/flows/' + quote(original, safe='') + '/copy',
                               {'newName': alias}, expected={201})
            executions_path = path + '/authentication/flows/' + alias + '/executions'
            _, executions = admin._request('GET', executions_path, expected={200})
            otp = [e for e in executions if e.get('providerId') == 'auth-otp-form']
            if len(otp) != 1:
                raise IdentityBootstrapError('Local MFA flow requires one OTP password branch; inspect custom authentication flows.')
            # Locate the parent subflow by nesting level in Keycloak's flattened order.
            index = executions.index(otp[0])
            parents = [e for e in executions[:index] if e.get('authenticationFlow')
                       and e.get('level', 0) == otp[0].get('level', 0) - 1]
            if not parents:
                raise IdentityBootstrapError('Local MFA password branch could not be identified.')
            parent = parents[-1]
            for execution in (parent, otp[0]):
                admin._request('PUT', executions_path, {'id': execution['id'], 'requirement': 'REQUIRED'}, expected={204})
            # Conditions and alternative second factors must not bypass required TOTP.
            start = executions.index(parent) + 1
            for execution in executions[start:]:
                if execution.get('level', 0) <= parent.get('level', 0):
                    break
                if execution['id'] != otp[0]['id']:
                    admin._request('PUT', executions_path, {'id': execution['id'], 'requirement': 'DISABLED'}, expected={204})
            # Keycloak moves an execution to the front of its flow when its
            # requirement becomes REQUIRED. Left alone, the OTP branch now precedes
            # the username/password form, and Keycloak refuses to start such a flow
            # at all: every sign-in attempt returns HTTP 400 with no login page.
            order_password_before_totp(admin, path, alias)
            update['browserFlow'] = alias
        # Preserve existing OTP policy so enrolled authenticators keep working.
        for key, value in {'otpPolicyType': 'totp', 'otpPolicyAlgorithm': 'HmacSHA1',
                           'otpPolicyDigits': 6, 'otpPolicyPeriod': 30, 'otpPolicyLookAheadWindow': 1}.items():
            if previous != '1' and current.get(key) is None:
                update[key] = value
        admin._request('PUT', path, update, expected={204})
        _, actual = admin._request('GET', path, expected={200})
        if (actual.get('passwordPolicy') != policy
                or actual.get('browserFlow') != update.get('browserFlow', current.get('browserFlow'))):
            raise IdentityBootstrapError('Local authentication policy verification failed.')
        if require_totp:
            # A flow that demands a second factor before the password branch is not
            # merely undesirable: Keycloak refuses to run it and every sign-in fails
            # with HTTP 400 before a login page is rendered. Confirm the applied flow
            # is executable rather than trusting the writes above.
            if not _password_precedes_totp(_flow_executions(admin, path, alias)):
                raise IdentityBootstrapError(
                    'Local sign-in flow is unusable: the password branch must precede the TOTP branch.')
        # Apply to clients overriding browserFlow too (notably Advanced).
        _, clients = admin._request('GET', path + '/clients', expected={200})
        flow_id = None
        if require_totp:
            _, flows = admin._request('GET', path + '/authentication/flows', expected={200})
            flow_id = next(f['id'] for f in flows if f['alias'] == alias)
        for client in clients:
            if realm == 'master' and client['clientId'] == 'security-admin-console' and flow_id:
                admin._request('PUT', path + '/clients/' + client['id'],
                               {'authenticationFlowBindingOverrides': {'browser': flow_id}}, expected={204})
            if client.get('directAccessGrantsEnabled') and not (realm == 'master' and client['clientId'] == 'admin-cli'):
                admin._request('PUT', path + '/clients/' + client['id'],
                               {'directAccessGrantsEnabled': False}, expected={204})
        attributes['rokorag.local-policy-version'] = POLICY_VERSION
        admin._request('PUT', path, {'attributes': attributes}, expected={204})


def configure_realm_hardening(admin):
    """One-time brute-force and session limits; later updates keep operator choices."""
    applied = []
    for realm in ('rokorag', 'master'):
        path = '/admin/realms/' + realm
        status, current = admin._request('GET', path, expected={200, 404})
        if status == 404:
            continue
        attributes = dict(current.get('attributes') or {})
        if attributes.get('rokorag.realm-hardening-version') == HARDENING_VERSION:
            continue
        desired = dict(REALM_HARDENING)
        # Preserve an explicit operator choice; replace only Keycloak's defaults.
        for key in TIGHTEN_WHEN_STRICTER:
            existing = current.get(key)
            if isinstance(existing, int) and existing > 0 and existing != KEYCLOAK_DEFAULTS[key]:
                desired[key] = existing
        # Remember-me sessions inherit the same explicit bounds rather than
        # silently falling back to Keycloak's unlimited default.
        desired['ssoSessionIdleTimeoutRememberMe'] = desired['ssoSessionIdleTimeout']
        desired['ssoSessionMaxLifespanRememberMe'] = desired['ssoSessionMaxLifespan']
        admin._request('PUT', path, desired, expected={204})
        _, actual = admin._request('GET', path, expected={200})
        mismatched = sorted(key for key, value in desired.items() if actual.get(key) != value)
        if mismatched:
            raise IdentityBootstrapError('Realm brute-force and session limits could not be verified.')
        attributes['rokorag.realm-hardening-version'] = HARDENING_VERSION
        admin._request('PUT', path, {'attributes': attributes}, expected={204})
        applied.append(realm)
    return applied


def client_path(admin, name):
    if not re.fullmatch(r'rokorag-host-maintenance-[0-9a-f]{32}', name):
        raise ValueError('Invalid maintenance generation')
    _, clients = admin._request('GET', '/admin/realms/master/clients?' + urlencode({'clientId': name}), expected={200})
    if len(clients) > 1:
        raise ValueError('Ambiguous maintenance client')
    return '/admin/realms/master/clients/' + clients[0]['id'] if clients else None


def effective_roles(admin, user_id, client_id):
    _, granted = admin._request('GET', '/admin/realms/master/users/' + user_id +
                                '/role-mappings/clients/' + client_id, expected={200})
    return {role['name'] for role in granted}


def create_client(admin, values):
    client = values['client_id']
    path = client_path(admin, client)
    if not path:
        admin._request('POST', '/admin/realms/master/clients', {
            'clientId': client, 'secret': values['client_secret'], 'enabled': True,
            'protocol': 'openid-connect', 'publicClient': False, 'serviceAccountsEnabled': True,
            'standardFlowEnabled': False, 'directAccessGrantsEnabled': False,
            'implicitFlowEnabled': False, 'fullScopeAllowed': True}, expected={201})
        path = client_path(admin, client)
    _, account = admin._request('GET', path + '/service-account-user', expected={200})
    for realm, cid in management_clients(admin).items():
        roles = []
        for permission in PERMISSIONS:
            _, role = admin._request('GET', '/admin/realms/master/clients/' + cid +
                                     '/roles/' + permission, expected={200})
            roles.append(role)
        admin._request('POST', '/admin/realms/master/users/' + account['id'] + '/role-mappings/clients/' + cid,
                       roles, expected={204})
        # Re-read the mapping: the credential must hold exactly the reviewed set,
        # so a Keycloak upgrade that widens defaults cannot pass silently.
        actual = effective_roles(admin, account['id'], cid)
        if actual != set(PERMISSIONS) or actual & set(WITHHELD):
            raise IdentityBootstrapError('Maintenance credential permissions could not be verified for ' + realm + '.')
    return {'status': 'ok'}


def verify_scope(admin):
    """Prove the exclusions hold live, not merely that we asked for them."""
    status, _ = admin._request('POST', '/admin/realms', {'realm': 'rokorag-scope-probe'},
                               expected={201, 401, 403})
    if status == 201:
        admin._request('DELETE', '/admin/realms/rokorag-scope-probe', expected={204})
        raise IdentityBootstrapError('Maintenance credential can create realms.')
    path = client_path(admin, admin.client_id or '')
    if not path:
        raise IdentityBootstrapError('Maintenance client is unavailable for scope verification.')
    _, account = admin._request('GET', path + '/service-account-user', expected={200})
    for cid in management_clients(admin).values():
        _, role = admin._request('GET', '/admin/realms/master/clients/' + cid + '/roles/impersonation',
                                 expected={200, 404})
        if not role:
            continue
        status, _ = admin._request('POST', '/admin/realms/master/users/' + account['id'] +
                                   '/role-mappings/clients/' + cid, [role], expected={201, 204, 401, 403})
        if status in {201, 204}:
            admin._request('DELETE', '/admin/realms/master/users/' + account['id'] +
                           '/role-mappings/clients/' + cid, [role], expected={204})
            raise IdentityBootstrapError('Maintenance credential can grant itself impersonation.')


def last_verified_login():
    with psycopg.connect(os.environ['DATABASE_URL']) as connection:
        return connection.execute('SELECT subject, verified_at FROM admin.identity_retirement_login '
                                  'WHERE singleton').fetchone()


def desired_personal_origins(chat_rows, direct_row):
    """Provider origins the host must provision Personal clients for."""
    from shared.chat_providers import public_origin
    from shared.direct_mcp import origin as direct_origin
    desired = {}
    for row in chat_rows:
        if row.get('enabled') and row.get('runtime_ready') and row.get('public_origin'):
            desired[row['provider']] = public_origin(row['public_origin'])
    if direct_row.get('enabled') and direct_row.get('ready'):
        try:
            desired['direct'] = direct_origin()
        except ValueError:
            # No public HTTPS origin is configured for direct access yet.
            pass
    return desired


def personal_clients(admin, service):
    """Provision Personal sign-in clients; Console never holds admin access."""
    from shared.chat_clients import ChatClientStore
    from shared.direct_mcp import DirectMcpStore
    desired = desired_personal_origins(ChatClientStore().clients(), DirectMcpStore().get())
    provisioned, skipped = [], []
    with psycopg.connect(os.environ['DATABASE_URL']) as connection:
        for provider, origin in sorted(desired.items()):
            try:
                client_id = admin.provision_personal_client(provider, origin, service.console_client_secret)
            except (IdentityBootstrapError, ValueError):
                # One malformed tunnel address must not stop all identity work.
                skipped.append(provider)
                continue
            connection.execute(
                'INSERT INTO admin.identity_personal_client(provider,client_id,origin,provisioned_at) '
                'VALUES(%s,%s,%s,now()) ON CONFLICT(provider) DO UPDATE SET client_id=excluded.client_id, '
                'origin=excluded.origin, provisioned_at=now()', (provider, client_id, origin))
            provisioned.append(provider)
        connection.execute('DELETE FROM admin.identity_personal_client WHERE NOT (provider = ANY(%s))',
                           (provisioned,))
    return {'status': 'ok', 'providers': provisioned, 'skipped': skipped}


def grant_pending_identity_administrator(service, admin):
    """Complete a deferred initial Identity grant; never re-add a removed role."""
    state = service.get_state()
    if state.initial_identity_subject and not state.identity_admin_granted_at:
        service.repository.grant_initial_identity_administrator(admin, state.initial_identity_subject)
        return True
    return False


def execute(action, values):
    service = IdentityBootstrapService.from_environment()
    admin = service.keycloak
    if action == 'bootstrap-denied':
        try:
            admin._token()
        except IdentityBootstrapError as error:
            if isinstance(error.__cause__, HTTPError) and error.__cause__.code in {400, 401}:
                return {'status': 'denied'}
            raise
        raise ValueError('Bootstrap credential still works')
    if action == 'prepare':
        admin.provision_base_realm(service.console_public_url, service.console_client_secret,
                                  service.gateway_public_url, service.gateway_client_secret)
        return {'status': 'ok'}
    if action == 'create-client':
        return create_client(admin, values)
    if action == 'delete-client':
        path = client_path(admin, values['client_id'])
        if path:
            admin._request('DELETE', path, expected={204})
        return {'status': 'ok'}
    if action == 'delete-recovery':
        if not re.fullmatch(r'rokorag-recovery-[0-9a-f]{16}', values['client_id']):
            raise ValueError('Invalid recovery client')
        _, clients = admin._request('GET', '/admin/realms/master/clients?' + urlencode({'clientId': values['client_id']}), expected={200})
        for client in clients:
            admin._request('DELETE', '/admin/realms/master/clients/' + client['id'], expected={204})
        return {'status': 'ok'}
    if action == 'verify':
        for realm in ('master', 'rokorag'):
            admin._request('GET', '/admin/realms/' + realm, expected={200})
            admin._request('GET', '/admin/realms/' + realm + '/users?max=1', expected={200})
        verify_scope(admin)
        admin.configure_audit_history()
        admin.configure_identity_administration()
        # An initial Identity grant deferred by a Console-only login completes here.
        grant_pending_identity_administrator(service, admin)
        return {'status': 'ok'}
    if action == 'policy':
        # Realm policy and the sign-in flow must be checked on every deployment, not
        # only when a maintenance credential is created or rotated. An installation
        # migrated by an older release can otherwise keep an unusable flow forever:
        # its version marker makes the migration skip it, and no rotation is due.
        configure_policy(admin)
        configure_realm_hardening(admin)
        return {'status': 'ok'}
    if action == 'bootstrap-id':
        _, users = admin._request('GET', '/admin/realms/master/users?' + urlencode({
            'username': admin.admin_username, 'exact': 'true'}), expected={200})
        if len(users) != 1 or users[0].get('serviceAccountClientId'):
            raise ValueError('Cannot identify bootstrap user')
        return {'status': 'ok', 'user_id': users[0]['id']}
    if action == 'retire':
        state = service.get_state()
        row = last_verified_login()
        if not row or not state.initial_identity_subject or row[0] != state.initial_identity_subject:
            return {'status': 'pending'}
        if row[1].timestamp() < values['not_before']:
            return {'status': 'pending'}
        grant_pending_identity_administrator(service, admin)
        state = service.get_state()
        human = admin.identity_administrator_candidate(subject=state.initial_identity_subject)
        _, roles = admin._request('GET', '/admin/realms/rokorag/users/' + human['id'] +
                                 '/role-mappings/realm/composite', expected={200})
        if IDENTITY_ADMIN_ROLE not in {r['name'] for r in roles}:
            return {'status': 'pending'}
        if state.identity_mode == 'local':
            _, user = admin._request('GET', '/admin/realms/rokorag/users/' + human['id'], expected={200})
            _, credentials = admin._request('GET', '/admin/realms/rokorag/users/' + human['id'] + '/credentials', expected={200})
            if user.get('requiredActions') or not any(c['type'] == 'otp' for c in credentials):
                return {'status': 'pending'}
        if not values.get('public_url'):
            raise IdentityBootstrapError('The public sign-in address is required to verify the broker.')
        admin.configure_advanced_administration(values['public_url'])
        path = '/admin/realms/master/users/' + quote(values['bootstrap_id'], safe='')
        status, _ = admin._request('GET', path, expected={200, 404})
        if status == 200:
            admin._request('PUT', path, {'enabled': False}, expected={204})
            admin._request('POST', path + '/logout', expected={204})
            admin._request('DELETE', path, expected={204})
        # Re-reading the user is the primary retirement evidence. The separate
        # password check runs afterwards, while admin-cli can still attempt a
        # password grant, so a denial there means the account is really gone.
        admin._request('GET', path, expected={404})
        return {'status': 'retired'}
    if action == 'personal-clients':
        return personal_clients(admin, service)
    if action == 'harden-admin-cli':
        _, cli = admin._request('GET', '/admin/realms/master/clients?clientId=admin-cli', expected={200})
        for client in cli:
            admin._request('PUT', '/admin/realms/master/clients/' + client['id'],
                           {'directAccessGrantsEnabled': False}, expected={204})
        return {'status': 'ok'}
    if action == 'audit':
        from console.services.keycloak_audit_setup import verify, AuditVerificationError
        try:
            verify(require_delivery=values.get('require_delivery', True))
        except AuditVerificationError as error:
            return {'status': 'error', 'stage': error.stage}
        return {'status': 'OK'}
    if action == 'ingress':
        from console.services.ingress_identity import main
        result = main()
        # A new public address changes every sign-in callback, Personal included.
        if result.get('status') in {'ok', 'skipped'}:
            personal_clients(admin, service)
        return result
    if action == 'recover-advanced':
        admin.configure_advanced_administration(os.environ['KEYCLOAK_PUBLIC_URL'])
        admin.configure_audit_history()
        return {'status': 'advanced_repaired'}
    from console.services.identity_install import provision
    return provision(service, action, values)


def main():
    stage = 'input'
    try:
        envelope = json.loads(sys.stdin.buffer.read(65537))
        action = str(envelope.get('action') or '')
        if not re.fullmatch(r'[a-z_-]{1,32}', action):
            raise ValueError('Unsupported maintenance action')
        stage = action
        credential = envelope.get('credential') or {}
        if credential:
            os.environ['ROKORAG_MAINTENANCE_CLIENT_ID'] = credential['client_id']
            os.environ['ROKORAG_MAINTENANCE_CLIENT_SECRET'] = credential['client_secret']
        result = execute(action, envelope.get('values') or {})
    except Exception:
        # Never print credential-bearing provider errors; report only a fixed stage.
        result = {'status': 'error', 'stage': stage}
    print(json.dumps(result), flush=True)


if __name__ == '__main__':
    main()
