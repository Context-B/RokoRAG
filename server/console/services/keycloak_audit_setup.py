"""Reconcile audit settings and verify an actual Keycloak configuration event.

Runs inside Console, using its existing administrator access. No new credentials.
"""
import json
import os
import sys
import time
from uuid import uuid4

from console.services.identity_bootstrap_service import KeycloakAdminClient
from shared.keycloak_audit import connect, diagnostics, USER_EVENTS, SOURCE_SQL


class AuditVerificationError(RuntimeError):
    def __init__(self, stage):
        super().__init__('KEYCLOAK_AUDIT_NOT_CONFIRMED')
        self.stage = stage


def verify(*, require_delivery=True, timeout=120):
    stage = 'configuration'
    try:
        if require_delivery and not os.environ.get('DATABASE_URL'):
            raise ValueError('Missing database configuration')
        admin = KeycloakAdminClient(os.environ.get('KEYCLOAK_URL', 'http://keycloak:8080'),
            os.environ['KEYCLOAK_BOOTSTRAP_ADMIN_USERNAME'], os.environ['KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD'])
        stage = 'authentication'
        admin._token()
        stage = 'policy'
        admin.configure_audit_history()
        stage = 'identity_permissions'
        admin.configure_identity_administration()
        if not require_delivery:
            return
        stage = 'history'
        with connect() as c:
            # Fail early on schema drift, before reporting setup success.
            c.execute('SELECT * FROM (' + SOURCE_SQL + ') history LIMIT 0', (USER_EVENTS,))
            # Recover a setup interrupted while its disabled probe client existed.
            saved = c.execute('SELECT probe_client_id FROM admin.keycloak_audit_status WHERE singleton').fetchone()['probe_client_id']
            stage = 'probe'
            if saved:
                admin._request('DELETE', '/admin/realms/master/clients/' + saved, expected={204, 404})
                c.execute('UPDATE admin.keycloak_audit_status SET probe_client_id=NULL WHERE singleton')
            # Preselect the UUID and save it before creating the resource, so retries can clean up.
            client_id = str(uuid4())
            c.execute('UPDATE admin.keycloak_audit_status SET probe_client_id=%s WHERE singleton', (client_id,))
            try:
                admin._request('POST', '/admin/realms/master/clients', {
                    'id': client_id, 'clientId': 'rokorag-audit-check-' + client_id,
                    'enabled': False, 'publicClient': True, 'protocol': 'openid-connect',
                    'standardFlowEnabled': False, 'directAccessGrantsEnabled': False,
                    'serviceAccountsEnabled': False}, expected={201})
                stage = 'delivery'
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    # This exact disabled client has a unique resource path and CREATE event.
                    row = c.execute("""SELECT e.id, r.id AS realm_id FROM keycloak.admin_event_entity e
                        JOIN keycloak.realm r ON r.id=e.realm_id
                        WHERE r.name='master' AND e.resource_type='CLIENT' AND e.operation_type='CREATE'
                          AND e.resource_path=%s ORDER BY e.admin_event_time DESC LIMIT 1""",
                        ('clients/' + client_id,)).fetchone()
                    if row and c.execute("""SELECT 1 FROM admin.keycloak_audit_receipts
                        WHERE source_kind='admin' AND realm_id=%s AND source_id=%s""",
                        (row['realm_id'], row['id'])).fetchone():
                        status = diagnostics(os.environ['DATABASE_URL'])
                        if not status['stale'] and not status['error_code']:
                            return
                    time.sleep(2)
                raise RuntimeError('KEYCLOAK_AUDIT_NOT_CONFIRMED')
            finally:
                # Preserve the original failure if cleanup also fails.
                failing = sys.exc_info()[0] is not None
                original_stage = stage
                stage = 'cleanup'
                try:
                    admin._request('DELETE', '/admin/realms/master/clients/' + client_id, expected={204, 404})
                    c.execute('UPDATE admin.keycloak_audit_status SET probe_client_id=NULL WHERE singleton')
                except Exception:
                    if not failing:
                        raise
                if failing:
                    stage = original_stage
    except Exception as error:
        raise AuditVerificationError(stage) from error


if __name__ == '__main__':
    try:
        verify(require_delivery='--local-only' not in sys.argv)
        print(json.dumps({'status': 'OK'}))
    except AuditVerificationError as error:
        print(json.dumps({'status': 'KEYCLOAK_AUDIT_NOT_CONFIRMED', 'stage': error.stage}))
        sys.exit(1)
