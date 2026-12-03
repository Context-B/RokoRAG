# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC
"""Server-setup provisioning. Invoked in-process by the host maintenance job.

Credentials arrive only on standard input to that job; this module never reads a
mounted administrator secret itself.
"""
import json
import os
import sys

import psycopg

from console.services.identity_bootstrap_service import IdentityBootstrapService, LocalIdentityInput


def provision(service, action, values=None):
    """Return a status object for a host setup action and its optional JSON inputs.

    Identity inventory and persisted setup state gate writes so retries cannot
    reconfigure a completed installation or replace another administrator.
    """
    state = service.get_state()
    try:
        inventory = service.keycloak.local_recovery_inventory()
    except Exception:
        return {'status': 'identity_lookup_failed'}
    if inventory == 'empty' and state.identity_mode == 'local':
        if action != 'create':
            return {'status': 'local_recovery_required', 'identity_mode': 'local'}
        values = values or {}
        state = service.recover_empty_local(LocalIdentityInput(values['username'], values['email'], values['password']))
        return {'status': state.status, 'identity_mode': state.identity_mode}
    if inventory in {'federated', 'federated_empty'} or state.identity_mode == 'enterprise_oidc':
        if action == 'create' or inventory in {'empty', 'federated_empty'}:
            return {'status': 'federation_repair_required'}
    if action == 'create' and inventory == 'existing':
        if not state.local_recovery_account:
            return {'status': 'identity_admin_selection_required', 'identity_mode': state.identity_mode}
    if state.local_recovery_account:
        subject = service.keycloak.recovery_account_subject(state.local_recovery_account)
        if not subject:
            return {'status': 'recovery_account_missing'}
        service.repository.grant_initial_identity_administrator(service.keycloak, subject)
        state = service.repository.save(status='awaiting_login_verification', identity_mode='local')
    if state.identity_mode in {'local', 'enterprise_oidc'}:
        service.keycloak.configure_identity_administration()
        service.keycloak._ensure_console_client(service.console_public_url, service.console_client_secret)
    if action == 'select-identity-administrator':
        candidate = service.keycloak.identity_administrator_candidate(username=(values or {})['username'])
        return {'status': 'identity_admin_candidate', 'account': candidate}
    if action == 'grant-identity-administrator':
        service.repository.grant_initial_identity_administrator(service.keycloak, (values or {})['subject'])
        state = service.get_state()
    if state.initial_identity_subject and not state.identity_admin_granted_at:
        service.repository.grant_initial_identity_administrator(service.keycloak, state.initial_identity_subject)
        state = service.get_state()
    if (state.initial_identity_subject and state.identity_admin_granted_at and state.identity_mode == 'local'
            and state.status in {'configuring', 'failed'}):
        # Account creation and the grant finished before setup lost its response.
        # Resume sign-in verification without asking for another account/password.
        state = service.repository.save(status='awaiting_login_verification', identity_mode='local')
    if state.status == 'awaiting_login_verification' or not state.setup_required:
        if not state.identity_admin_granted_at and not (
                state.status == 'awaiting_login_verification' and state.identity_admin_auto_assign):
            return {'status': 'identity_admin_selection_required', 'identity_mode': state.identity_mode}
        return {'status': state.status, 'identity_mode': state.identity_mode}
    if action == 'status':
        if inventory in {'existing', 'federated'}:
            return {'status': 'identity_admin_selection_required', 'identity_mode': state.identity_mode}
        return {'status': 'required', 'identity_mode': state.identity_mode}
    if action == 'instance-name' and inventory == 'empty' and state.identity_mode is None:
        return initial_instance_name(service.keycloak, values or {})
    if action != 'create':
        raise ValueError('Invalid operation')
    # Do not replace an interrupted federation configuration with a local account.
    if state.identity_mode not in {None, 'no_auth', 'local'}:
        return {'status': 'federation_repair_required'}
    values = values or {}
    state = service.configure_local(LocalIdentityInput(
        values['username'], values['email'], values['password']))
    return {'status': state.status, 'identity_mode': state.identity_mode}


def initial_instance_name(admin, values):
    """Read or initialize the realm display name during fresh host setup.

    An empty input probes for a saved choice. The marker distinguishes an
    explicit choice of RokoRAG from the bootstrap default. The display name
    itself is authoritative, including subsequent edits in Keycloak.
    """
    path = '/admin/realms/rokorag'
    _, realm = admin._request('GET', path, expected={200})
    attributes = dict(realm.get('attributes') or {})
    saved = realm.get('displayName') or ''
    if attributes.get('rokorag.instance-named') or saved not in ('', 'RokoRAG'):
        return {'status': 'instance_name', 'name': saved}
    if 'name' not in values:
        return {'status': 'instance_name', 'name': ''}
    name = values['name']
    if not isinstance(name, str) or not name.strip() or ':' in name:
        raise ValueError('Enter an instance name without a colon.')
    name = name.strip()
    attributes['rokorag.instance-named'] = '1'
    admin._request('PUT', path, {'displayName': name, 'attributes': attributes}, expected={204})
    return {'status': 'instance_name', 'name': name}


def main():
    try:
        action = sys.argv[1]
        values = None
        if action in {'create', 'instance-name', 'select-identity-administrator', 'grant-identity-administrator', 'recover-advanced'}:
            raw = sys.stdin.buffer.read(16385)
            if len(raw) > 16384:
                raise ValueError('Oversized input')
            values = json.loads(raw)
        if action == 'recover-advanced':
            from shared.public_urls import from_environment
            service = IdentityBootstrapService.from_environment()
            admin = service.keycloak
            if values and values.get('client_id'):
                # Temporary host-recovery service credentials arrive only on stdin.
                from urllib.parse import urlencode
                from urllib.request import Request
                response = admin._open_json(Request(admin.base_url + '/realms/master/protocol/openid-connect/token',
                    data=urlencode({'grant_type': 'client_credentials', 'client_id': values['client_id'],
                                    'client_secret': values['client_secret']}).encode(), method='POST'),
                    'Temporary identity recovery authentication failed.')
                admin._access_token = response['access_token']
            try:
                admin.configure_advanced_administration(from_environment('KEYCLOAK_PUBLIC_URL'))
                admin.configure_audit_history()
            finally:
                if values and values.get('client_id'):
                    from urllib.parse import urlencode
                    _, clients = admin._request('GET', '/admin/realms/master/clients?' +
                        urlencode({'clientId': values['client_id']}), expected={200})
                    for client in clients:
                        admin._request('DELETE', '/admin/realms/master/clients/' + client['id'], expected={204})
            print(json.dumps({'status': 'advanced_repaired'}))
            return 0
        # Serialize separate setup processes, including attempts on other Swarm nodes.
        with psycopg.connect(os.environ['DATABASE_URL']) as connection:
            connection.execute('SELECT pg_advisory_xact_lock(8675309001)')
            result = provision(IdentityBootstrapService.from_environment(), action, values)
    except Exception:
        # Provider errors may contain credentials or response bodies. Do not print them.
        result = {'status': 'error'}
    print(json.dumps(result))
    return 0  # The caller handles the bounded status, never raw Docker stderr.


if __name__ == '__main__':
    raise SystemExit(main())
