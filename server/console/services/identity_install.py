# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC
"""Private server-setup entry point. Credentials arrive only on standard input."""
import json
import os
import sys

import psycopg

from console.services.identity_bootstrap_service import IdentityBootstrapService, LocalIdentityInput


def provision(service, action, values=None):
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
    if action != 'create':
        raise ValueError('Invalid operation')
    # Do not replace an interrupted federation configuration with a local account.
    if state.identity_mode not in {None, 'no_auth', 'local'}:
        return {'status': 'federation_repair_required'}
    values = values or {}
    state = service.configure_local(LocalIdentityInput(
        values['username'], values['email'], values['password']))
    return {'status': state.status, 'identity_mode': state.identity_mode}


def main():
    try:
        action = sys.argv[1]
        values = None
        if action in {'create', 'select-identity-administrator', 'grant-identity-administrator'}:
            raw = sys.stdin.buffer.read(16385)
            if len(raw) > 16384:
                raise ValueError('Oversized input')
            values = json.loads(raw)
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
