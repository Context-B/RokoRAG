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
    if state.status == 'awaiting_login_verification' or not state.setup_required:
        return {'status': state.status, 'identity_mode': state.identity_mode}
    if action == 'status':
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
        if action == 'create':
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
