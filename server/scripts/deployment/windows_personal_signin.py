"""Reconcile Windows Personal sign-in for local desktop and Cloudflare clients.

The Windows host runs main in a disposable container using its existing Console
image. It takes the host maintenance credential on stdin, reads desired state
from PostgreSQL, and records it only after successful Keycloak provisioning.
"""
import json
import os
import sys

import psycopg

from console.services.identity_bootstrap_service import IdentityBootstrapService
from shared.chat_clients import ChatClientStore, CLOUDFLARE_ENDPOINT
from shared.chat_providers import public_origin


def _desired_origin(provider):
    """Return the configured HTTPS origin once Native acknowledges this provider."""
    if provider == 'direct':
        from shared.direct_mcp import DirectMcpStore, origin
        direct = DirectMcpStore().get()
        return origin() if direct['enabled'] and direct['ready'] else None
    for row in ChatClientStore().clients():
        if (row['provider'] == 'claude' and row['credential_endpoint'] == CLOUDFLARE_ENDPOINT
                and row['enabled'] and row['runtime_ready'] and row['public_origin']):
            return public_origin(row['public_origin'])
    return None


def reconcile(connection, service, provider='claude'):
    """Provision one provider on a dedicated connection and return ready or waiting."""
    # The one-shot command and the foreground deployer can overlap. PostgreSQL
    # releases this installation's session lock when the connection closes.
    connection.execute("SELECT pg_advisory_lock(hashtext(%s))", (f'rokorag.windows.{provider}.personal',))
    origin = _desired_origin(provider)
    if origin is None:
        return 'waiting'
    recorded = connection.execute("SELECT origin FROM admin.identity_personal_client WHERE provider=%s", (provider,)).fetchone()
    if recorded and recorded[0] == origin:
        return 'ready'
    # Invalidate the old record before contacting Keycloak. A failure partway
    # through the update may already have changed the callback there.
    if recorded:
        connection.execute("DELETE FROM admin.identity_personal_client WHERE provider=%s", (provider,))
    client_id = service.keycloak.provision_personal_client(provider, origin, service.console_client_secret)
    if _desired_origin(provider) != origin:
        return 'waiting'
    connection.execute(
        "INSERT INTO admin.identity_personal_client(provider,client_id,origin,provisioned_at) "
        "VALUES(%s,%s,%s,now()) ON CONFLICT(provider) DO UPDATE SET client_id=excluded.client_id, "
        'origin=excluded.origin, provisioned_at=now()', (provider, client_id, origin))
    return 'ready'


def main():
    """Read credentials from the private pipe and return only a fixed status as JSON."""
    try:
        credential = json.load(sys.stdin)
        os.environ['ROKORAG_MAINTENANCE_CLIENT_ID'] = credential['client_id']
        os.environ['ROKORAG_MAINTENANCE_CLIENT_SECRET'] = credential['client_secret']
        service = IdentityBootstrapService.from_environment()
        state = service.get_state()
        status = 'waiting'
        if not state.setup_required and state.identity_mode == 'local':
            # Fail promptly during shutdown or an overlapping maintenance job.
            with psycopg.connect(os.environ['DATABASE_URL'], connect_timeout=5, autocommit=True,
                                 options='-c lock_timeout=5000 -c statement_timeout=10000') as connection:
                reconcile(connection, service, 'direct')
                status = reconcile(connection, service)
    except Exception:
        # Database and provider exceptions may contain connection details.
        status = 'error'
    print(json.dumps({'status': status}), flush=True)


if __name__ == '__main__':
    main()
