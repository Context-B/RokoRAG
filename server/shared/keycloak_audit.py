"""Read-only adapter for Keycloak 26.7.2 history; only delivery receipts are ours.

Never read details_json, representation, session IDs or submitted usernames.
No timestamp cursor: a late commit remains pending until its receipt exists.
"""
from datetime import datetime, timezone, timedelta
import os
import re
import unicodedata
from uuid import UUID, uuid5

import psycopg
from psycopg.rows import dict_row
from rokorag.native.v1.audit_pb2 import KeycloakAuditSource
from shared.audit_context import AuditContext
from shared.native_audit import NativeAuditClient, NativeAuditError

RETENTION_SECONDS = 90 * 86400
REALMS = ('master', 'rokorag')
_USER_ACTIONS = '''LOGIN LOGOUT REGISTER CLIENT_LOGIN UPDATE_EMAIL UPDATE_PROFILE
UPDATE_PASSWORD RESET_PASSWORD UPDATE_TOTP REMOVE_TOTP UPDATE_CREDENTIAL REMOVE_CREDENTIAL
VERIFY_EMAIL VERIFY_PROFILE GRANT_CONSENT UPDATE_CONSENT REVOKE_GRANT DELETE_ACCOUNT
FEDERATED_IDENTITY_LINK REMOVE_FEDERATED_IDENTITY IDENTITY_PROVIDER_LINK_ACCOUNT
IDENTITY_PROVIDER_LOGIN IDENTITY_PROVIDER_FIRST_LOGIN IMPERSONATE EXECUTE_ACTIONS
CLIENT_REGISTER CLIENT_UPDATE CLIENT_DELETE USER_DISABLED_BY_PERMANENT_LOCKOUT
USER_DISABLED_BY_TEMPORARY_LOCKOUT'''.split()
USER_EVENTS = sorted(set(_USER_ACTIONS + [t + '_ERROR' for t in _USER_ACTIONS] +
                         ['CODE_TO_TOKEN_ERROR', 'REFRESH_TOKEN_ERROR', 'INTROSPECT_TOKEN_ERROR']))
NAMESPACE = UUID('cb0a3327-c1ba-4dd5-8c91-8ebfddc9c907')
LOCK_ID = 734819205

# Explicit column selection is also a compatibility check against the pinned image.
SOURCE_SQL = """
SELECT 'user' AS source_kind, e.id AS source_id, e.realm_id, r.name AS realm_name,
       e.event_time AS occurred_ms, e.type AS event_type, e.user_id AS actor_user_id,
       e.realm_id AS actor_realm_id, e.client_id, '' AS resource_type, '' AS resource_path,
       (e.error IS NOT NULL OR e.type LIKE '%%_ERROR') AS failed, u.username AS actor_display_name
FROM keycloak.event_entity e JOIN keycloak.realm r ON r.id=e.realm_id
LEFT JOIN keycloak.user_entity u ON u.id=e.user_id AND u.realm_id=e.realm_id
WHERE r.name IN ('master','rokorag') AND e.type=ANY(%s)
UNION ALL
SELECT 'admin', e.id, e.realm_id, r.name, e.admin_event_time, e.operation_type,
       e.auth_user_id, e.auth_realm_id, e.auth_client_id, e.resource_type, e.resource_path,
       e.error IS NOT NULL, u.username
FROM keycloak.admin_event_entity e JOIN keycloak.realm r ON r.id=e.realm_id
LEFT JOIN keycloak.user_entity u ON u.id=e.auth_user_id AND u.realm_id=e.auth_realm_id
WHERE r.name IN ('master','rokorag')
"""
PENDING_SQL = "WITH source AS (" + SOURCE_SQL + """ ) SELECT s.* FROM source s
WHERE NOT EXISTS (SELECT 1 FROM admin.keycloak_audit_receipts d
  WHERE d.source_kind=s.source_kind AND d.realm_id=s.realm_id AND d.source_id=s.source_id)
"""


def clean(value):
    return ''.join(c for c in str(value or '') if not unicodedata.category(c).startswith('C'))[:256]


def submission(row):
    source_id = str(UUID(row['source_id']))
    event_id = str(uuid5(NAMESPACE, f"{row['source_kind']}:{row['realm_id']}:{source_id}"))
    # Resource paths can contain caller-supplied names. Retain UUID components only.
    resource_id = ''
    for part in (row['resource_path'] or '').split('/'):
        try:
            resource_id = str(UUID(part))
        except ValueError:
            pass
    event_type = row['event_type'] or 'UNKNOWN'
    if not re.fullmatch(r'[A-Z][A-Z0-9_]{0,63}', event_type):
        event_type = 'UNKNOWN'
    source = KeycloakAuditSource(event_id=source_id, occurred_unix_ms=row['occurred_ms'],
        realm_id=clean(row['realm_id']), realm_name=row['realm_name'], event_type=event_type,
        actor_user_id=clean(row['actor_user_id']), actor_realm_id=clean(row['actor_realm_id']),
        client_id=clean(row['client_id']), resource_type=clean(row['resource_type']),
        resource_id=resource_id, actor_display_name=clean(row['actor_display_name']))
    action = (row['resource_path'] or '').rsplit('/', 1)[-1]
    if action in {'reset-password', 'logout', 'execute-actions-email', 'send-verify-email', 'impersonation'}:
        source.resource_action = action
    context = AuditContext('', '', '', '', event_id, 'system')
    return dict(event_uuid=event_id, operation_uuid=event_id, action='keycloak.' + row['source_kind'],
        outcome='failed' if row['failed'] else 'succeeded', reason='KEYCLOAK_REPORTED',
        context=context, keycloak=source)


def connect(database_url=None):
    return psycopg.connect(database_url or os.environ['DATABASE_URL'], autocommit=True,
                          row_factory=dict_row, connect_timeout=5, options='-c statement_timeout=15000')


def drain(connection, client=None, limit=20):
    """At-least-once, one confirmation/receipt per event; session lock spans RPCs."""
    client = client or NativeAuditClient()
    if not connection.execute('SELECT pg_try_advisory_lock(%s) AS locked', (LOCK_ID,)).fetchone()['locked']:
        return 0
    sent = 0
    error_code = ''
    try:
        rows = connection.execute(PENDING_SQL + """ ORDER BY
            CASE WHEN source_kind='admin' AND resource_path='clients/' ||
              (SELECT probe_client_id FROM admin.keycloak_audit_status WHERE singleton) THEN 0 ELSE 1 END,
            occurred_ms, source_kind, source_id LIMIT %s""",
                                  (USER_EVENTS, limit)).fetchall()
        for row in rows:
            request = submission(row)
            client.submit_sync(**request)
            # Receipt and status are committed together, only after confirmed recording.
            with connection.transaction():
                connection.execute('INSERT INTO admin.keycloak_audit_receipts '
                    '(source_kind,realm_id,source_id,event_uuid) VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING',
                    (row['source_kind'], row['realm_id'], row['source_id'], request['event_uuid']))
                connection.execute('UPDATE admin.keycloak_audit_status SET last_delivery_at=now() WHERE singleton')
            sent += 1
        # Never mutate Keycloak history. Remove receipts only after the source has gone.
        connection.execute("""DELETE FROM admin.keycloak_audit_receipts d WHERE
          (d.source_kind='user' AND NOT EXISTS (SELECT 1 FROM keycloak.event_entity e WHERE e.id=d.source_id AND e.realm_id=d.realm_id)) OR
          (d.source_kind='admin' AND NOT EXISTS (SELECT 1 FROM keycloak.admin_event_entity e WHERE e.id=d.source_id AND e.realm_id=d.realm_id))""")
        return sent
    except NativeAuditError as error:
        error_code = error.category
        raise
    except (psycopg.Error, ValueError, TypeError):
        error_code = 'KEYCLOAK_HISTORY_UNAVAILABLE'
        raise
    finally:
        try:
            try:
                stats = connection.execute('SELECT count(*) AS count, min(occurred_ms) AS oldest FROM (' + PENDING_SQL + ') pending',
                                           (USER_EVENTS,)).fetchone()
            except psycopg.Error:
                connection.execute("""UPDATE admin.keycloak_audit_status SET
                  error_code='KEYCLOAK_HISTORY_UNAVAILABLE', outage_since=coalesce(outage_since,now()),
                  possible_history_loss=possible_history_loss OR
                    coalesce(coalesce(outage_since,checked_at) < now()-interval '90 days',false),
                  checked_at=now() WHERE singleton""")
                raise
            oldest = datetime.fromtimestamp(stats['oldest'] / 1000, timezone.utc) if stats['oldest'] else None
            connection.execute("""UPDATE admin.keycloak_audit_status SET
              possible_history_loss=possible_history_loss OR
                coalesce(coalesce(outage_since,checked_at) < now()-interval '90 days',false),
              outage_since=CASE WHEN %s<>'' THEN coalesce(outage_since,now()) ELSE NULL END,
              checked_at=now(), pending_count=%s, oldest_pending_at=%s, error_code=%s WHERE singleton""",
              (error_code, stats['count'], oldest, error_code))
        finally:
            connection.execute('SELECT pg_advisory_unlock(%s)', (LOCK_ID,))


def diagnostics(database_url=None):
    if database_url is None and os.environ.get('NATIVE_AGENT_CLIENT_MODE') != 'grpc':
        return {'local_only': True}
    try:
        with connect(database_url) as c:
            status = c.execute('SELECT * FROM admin.keycloak_audit_status WHERE singleton').fetchone()
        now = datetime.now(timezone.utc)
        status['stale'] = not status['checked_at'] or now - status['checked_at'] > timedelta(minutes=3)
        status['expiry_risk'] = bool(status['oldest_pending_at'] and now - status['oldest_pending_at'] > timedelta(days=83))
        status['possible_history_loss'] |= bool(status['checked_at'] and now - status['checked_at'] > timedelta(days=90))
        return status
    except (psycopg.Error, KeyError, TypeError):
        return {'stale': True, 'error_code': 'KEYCLOAK_HISTORY_UNAVAILABLE'}
