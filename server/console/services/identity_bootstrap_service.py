# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Provision the Console identity realm through IdentityBootstrapService.

Its Keycloak admin client makes network requests and its repository persists
bootstrap progress so setup can continue after an interrupted first sign-in.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from uuid import uuid4
from dataclasses import dataclass
from datetime import datetime
from email.utils import parseaddr
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlparse
from urllib.request import Request, urlopen

import psycopg
from shared.bifrost_settings import environment_value


REALM_NAME = "rokorag"
CONSOLE_CLIENT_ID = "rokorag-console"
GATEWAY_CLIENT_ID = "rokorag-gateway"
BIFROST_CLIENT_ID = "rokorag-bifrost"
ADMIN_GROUP = "rokorag-administrators"
from shared.permissions import (IDENTITY_ADMIN_ROLE, PIPELINE_ADMIN_ROLE, INDEXING_ADMIN_ROLE,
                                APPLICATION_ROLES, API_AUDIENCE)
IDENTITY_CONFIG_VERSION = 1
_CONFIGURE_LOCK = threading.Lock()


class IdentityBootstrapError(RuntimeError):
    """Raised when first-install identity configuration cannot safely continue."""


@dataclass(frozen=True, slots=True)
class IdentityBootstrapState:
    status: str = "pending"
    identity_mode: str | None = None
    issuer_url: str | None = None
    provider_alias: str | None = None
    administrator_claim: str | None = None
    administrator_claim_value: str | None = None
    last_error: str | None = None
    completed_at: datetime | None = None
    initial_identity_subject: str | None = None
    identity_admin_granted_at: datetime | None = None
    identity_admin_auto_assign: bool = False
    local_recovery_account: dict | None = None

    @property
    def setup_required(self) -> bool:
        return self.status != "complete" or self.identity_mode == "no_auth"


@dataclass(frozen=True, slots=True)
class LocalIdentityInput:
    username: str
    email: str
    temporary_password: str


@dataclass(frozen=True, slots=True)
class EnterpriseOidcInput:
    issuer_url: str
    client_id: str
    client_secret: str
    administrator_claim: str
    administrator_claim_value: str
    provider_alias: str = "enterprise"


class IdentityBootstrapRepository:
    def __init__(self, database_url: str) -> None:
        self.database_url = database_url

    def install_password_pending(self) -> bool:
        """Return whether the initial local administrator still owes a password change.

        Keycloak removes UPDATE_PASSWORD when the credential is replaced, even if
        MFA enrollment or the first Console callback is still outstanding. Read
        only the required action and setup state, never the credential itself.
        """
        with psycopg.connect(self.database_url) as connection:
            return connection.execute("""
                SELECT EXISTS (
                    SELECT 1 FROM admin.identity_bootstrap AS setup
                    JOIN keycloak.user_required_action AS action
                      ON action.user_id = setup.initial_identity_subject
                    WHERE setup.singleton AND setup.identity_mode = 'local'
                      AND setup.status = 'awaiting_login_verification'
                      AND action.required_action = 'UPDATE_PASSWORD'
                )
            """).fetchone()[0]

    def get(self) -> IdentityBootstrapState:
        query = """
            SELECT status, identity_mode, issuer_url, provider_alias,
                   administrator_claim, administrator_claim_value,
                   last_error, completed_at, initial_identity_subject,
                   identity_admin_granted_at, identity_admin_auto_assign, local_recovery_account
            FROM admin.identity_bootstrap
            WHERE singleton = true
        """
        try:
            with psycopg.connect(self.database_url) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(query)
                    row = cursor.fetchone()
        except psycopg.Error as error:
            raise IdentityBootstrapError("Unable to load identity setup state.") from error
        if row is None:
            return IdentityBootstrapState()
        return IdentityBootstrapState(
            status=str(row[0]),
            identity_mode=str(row[1]),
            issuer_url=str(row[2]) if row[2] else None,
            provider_alias=str(row[3]) if row[3] else None,
            administrator_claim=str(row[4]) if row[4] else None,
            administrator_claim_value=str(row[5]) if row[5] else None,
            last_error=str(row[6]) if row[6] else None,
            completed_at=row[7],
            initial_identity_subject=row[8],
            identity_admin_granted_at=row[9],
            identity_admin_auto_assign=bool(row[10]),
            local_recovery_account=row[11],
        )

    def save(
        self,
        *,
        status: str,
        identity_mode: str,
        issuer_url: str | None = None,
        provider_alias: str | None = None,
        administrator_claim: str | None = None,
        administrator_claim_value: str | None = None,
        last_error: str | None = None,
    ) -> IdentityBootstrapState:
        completed = status == "complete"
        query = """
            INSERT INTO admin.identity_bootstrap (
                singleton, status, identity_mode, issuer_url, provider_alias,
                administrator_claim, administrator_claim_value, config_version,
                last_error, completed_at, identity_admin_auto_assign
            )
            VALUES (true, %s, %s, %s, %s, %s, %s, %s, %s,
                    CASE WHEN %s THEN now() ELSE NULL END, true)
            ON CONFLICT (singleton) DO UPDATE SET
                status = EXCLUDED.status,
                identity_mode = EXCLUDED.identity_mode,
                issuer_url = EXCLUDED.issuer_url,
                provider_alias = EXCLUDED.provider_alias,
                administrator_claim = EXCLUDED.administrator_claim,
                administrator_claim_value = EXCLUDED.administrator_claim_value,
                config_version = EXCLUDED.config_version,
                last_error = EXCLUDED.last_error,
                updated_at = now(),
                completed_at = EXCLUDED.completed_at
        """
        try:
            with psycopg.connect(self.database_url) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        query,
                        (
                            status,
                            identity_mode,
                            issuer_url,
                            provider_alias,
                            administrator_claim,
                            administrator_claim_value,
                            IDENTITY_CONFIG_VERSION,
                            last_error,
                            completed,
                        ),
                    )
        except psycopg.Error as error:
            raise IdentityBootstrapError("Unable to save identity setup state.") from error
        return self.get()

    def begin_local_recovery(self, username: str, marker: str) -> None:
        # Persist the account's unique marker before contacting Keycloak, so a lost create
        # response can be resumed without asking for or replacing its password.
        with psycopg.connect(self.database_url) as connection:
            connection.execute("UPDATE admin.identity_bootstrap SET status='configuring', "
                               "initial_identity_subject=NULL, identity_admin_granted_at=NULL, "
                               "local_recovery_account=%s::jsonb, "
                               "completed_at=NULL, last_error=NULL, updated_at=now() "
                               "WHERE singleton=true", (json.dumps({'username': username, 'marker': marker}),))

    def grant_initial_identity_administrator(self, keycloak, subject: str) -> None:
        # Serialize browser completion and installer retries. Persist the selected
        # subject before the external grant, then resume that same grant on retry.
        try:
            with psycopg.connect(self.database_url, autocommit=True) as connection:
                connection.execute('SELECT pg_advisory_lock(8675309002)')
                state = self.get()
                if state.identity_admin_granted_at:
                    return  # Never restore a deliberately removed role.
                if state.initial_identity_subject and state.initial_identity_subject != subject:
                    raise IdentityBootstrapError('Another account was already selected for Identity administration.')
                keycloak.identity_administrator_candidate(subject=subject)
                connection.execute('UPDATE admin.identity_bootstrap SET initial_identity_subject=%s '
                                   'WHERE singleton=true', (subject,))
                keycloak.grant_identity_administrator(subject)
                connection.execute('UPDATE admin.identity_bootstrap SET identity_admin_granted_at=now(), local_recovery_account=NULL, '
                                   'updated_at=now() WHERE singleton=true')
        except psycopg.Error as error:
            raise IdentityBootstrapError('Unable to record the initial Identity administrator grant; rerun setup.') from error

    def record_selected_administrator(self, subject: str) -> None:
        """Persist the chosen subject. The privileged grant happens on the host."""
        try:
            with psycopg.connect(self.database_url) as connection:
                connection.execute('SELECT pg_advisory_xact_lock(8675309002)')
                connection.execute(
                    'UPDATE admin.identity_bootstrap SET initial_identity_subject=%s '
                    'WHERE singleton AND (initial_identity_subject IS NULL OR initial_identity_subject=%s)',
                    (subject, subject))
        except psycopg.Error as error:
            raise IdentityBootstrapError('Unable to record the initial Identity administrator.') from error

    def record_verified_login(self, subject: str) -> None:
        """Mark bootstrap-retirement eligibility for a freshly verified sign-in."""
        try:
            with psycopg.connect(self.database_url) as connection:
                connection.execute(
                    'INSERT INTO admin.identity_retirement_login(singleton, subject, verified_at) '
                    'SELECT true, %s, now() FROM admin.identity_bootstrap '
                    'WHERE singleton AND initial_identity_subject=%s '
                    'ON CONFLICT(singleton) DO UPDATE SET subject=excluded.subject, verified_at=excluded.verified_at',
                    (subject, subject))
        except psycopg.Error as error:
            raise IdentityBootstrapError('Bootstrap retirement eligibility could not be recorded.') from error

    def complete_after_verified_administrator(self) -> IdentityBootstrapState:
        try:
            with psycopg.connect(self.database_url) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        UPDATE admin.identity_bootstrap
                        SET status = 'complete', completed_at = now(), updated_at = now(),
                            last_error = NULL
                        WHERE singleton = true
                          AND status = 'awaiting_login_verification'
                        """
                    )
                    if cursor.rowcount != 1:
                        cursor.execute(
                            "SELECT status FROM admin.identity_bootstrap WHERE singleton = true"
                        )
                        row = cursor.fetchone()
                        if row is None or str(row[0]) != "complete":
                            raise IdentityBootstrapError(
                                "Identity setup is not waiting for administrator verification."
                            )
        except IdentityBootstrapError:
            raise
        except psycopg.Error as error:
            raise IdentityBootstrapError("Unable to complete identity setup.") from error
        return self.get()


class KeycloakAdminClient:
    def __init__(
        self,
        base_url: str,
        admin_username: str,
        admin_password: str,
        *,
        opener: Callable[..., Any] = urlopen,
        timeout_seconds: float = 10.0,
        client_id: str | None = None,
        client_secret: str | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.admin_username = admin_username
        self.admin_password = admin_password
        self.client_id = client_id
        self.client_secret = client_secret
        self.opener = opener
        self.timeout_seconds = timeout_seconds
        self._access_token: str | None = None
        self._token_expires_at = float('inf')

    def provision_base_realm(
        self,
        console_public_url: str,
        console_client_secret: str,
        gateway_public_url: str = "",
        gateway_client_secret: str = "",
        bifrost_public_url: str = "",
        bifrost_client_secret: str = "",
    ) -> None:
        """Create or reconcile the RokoRAG realm and clients through the admin API.

        Inputs are public client URLs and their corresponding OIDC secrets.
        Existing realms retain their display name and unrelated attributes.
        Successful reconciliation returns no value.
        """
        if not console_client_secret:
            raise IdentityBootstrapError("The Console OIDC client secret is not configured.")
        from shared.keycloak_audit import RETENTION_SECONDS, USER_EVENTS
        realm = {
            "realm": REALM_NAME,
            "displayName": "RokoRAG",
            "enabled": True,
            "registrationAllowed": False,
            "resetPasswordAllowed": True,
            "loginWithEmailAllowed": True,
            "duplicateEmailsAllowed": False,
            "eventsEnabled": True,
            "eventsExpiration": RETENTION_SECONDS,
            "enabledEventTypes": USER_EVENTS,
            "adminEventsEnabled": True,
            "adminEventsDetailsEnabled": False,
            "attributes": {"adminEventsExpiration": str(RETENTION_SECONDS)},
            "roles": {
                "realm": [
                    {"name": PIPELINE_ADMIN_ROLE, "description": "Manage pipelines, backups and shared configuration"},
                    {"name": INDEXING_ADMIN_ROLE, "description": "Manage folders and indexing"},
                ]
            },
            "groups": [
                {"name": ADMIN_GROUP, "realmRoles": [PIPELINE_ADMIN_ROLE, INDEXING_ADMIN_ROLE]},
            ],
        }
        status, existing = self._request("GET", f"/admin/realms/{REALM_NAME}", expected={200, 404})
        if status == 404:
            self._request("POST", "/admin/realms", realm, expected={201})
        elif isinstance(existing, dict):
            changes = {}
            if existing.get('loginTheme') == 'rokorag':
                changes['loginTheme'] = ''
            if (existing.get('attributes') or {}).get('frontendUrl'):
                attributes = dict(existing['attributes'])
                attributes.pop('frontendUrl')
                changes['attributes'] = attributes
            if changes:
                self._request('PUT', f'/admin/realms/{REALM_NAME}', changes, expected={204})
        self.configure_audit_history()
        self.configure_identity_administration()
        self._ensure_console_client(console_public_url, console_client_secret)
        if gateway_public_url and gateway_client_secret:
            self._ensure_gateway_client(gateway_public_url, gateway_client_secret)
        # Model management uses the Console session; no separate gateway OIDC client.

    def configure_audit_history(self) -> None:
        from shared.keycloak_audit import REALMS, RETENTION_SECONDS, USER_EVENTS
        for name in REALMS:
            path = '/admin/realms/' + name
            status, realm = self._request('GET', path, expected={200, 404})
            if status == 404:
                if name == 'master':
                    raise IdentityBootstrapError('Keycloak master realm is unavailable.')
                continue  # Initial administrator setup creates the application realm later.
            _, events = self._request('GET', path + '/events/config', expected={200})
            desired = {**events, 'eventsEnabled': True, 'eventsExpiration': RETENTION_SECONDS,
                'adminEventsEnabled': True, 'adminEventsDetailsEnabled': False,
                'enabledEventTypes': sorted((set(events.get('enabledEventTypes') or []) | set(USER_EVENTS)) - {'REFRESH_TOKEN'})}
            # The events endpoint preserves other realm properties and existing listeners.
            if events != desired:
                self._request('PUT', path + '/events/config', desired, expected={204})
            attributes = dict(realm.get('attributes') or {})
            if attributes.get('adminEventsExpiration') != str(RETENTION_SECONDS):
                attributes['adminEventsExpiration'] = str(RETENTION_SECONDS)
                self._request('PUT', path, {'attributes': attributes}, expected={204})
            _, actual = self._request('GET', path + '/events/config', expected={200})
            _, actual_realm = self._request('GET', path, expected={200})
            if (any(actual.get(k) != desired[k] for k in ('eventsEnabled', 'eventsExpiration', 'adminEventsEnabled', 'adminEventsDetailsEnabled'))
                    or not set(USER_EVENTS).issubset(actual.get('enabledEventTypes') or [])
                    or (actual_realm.get('attributes') or {}).get('adminEventsExpiration') != str(RETENTION_SECONDS)):
                raise IdentityBootstrapError('Keycloak audit settings could not be verified.')

    def configure_identity_administration(self) -> None:
        path = f'/admin/realms/{REALM_NAME}'
        status, _ = self._request('GET', path, expected={200, 404})
        if status == 404:
            return  # Initial realm provisioning has not run yet.
        for name in (PIPELINE_ADMIN_ROLE, INDEXING_ADMIN_ROLE):
            status, _ = self._request('GET', path + '/roles/' + name, expected={200, 404})
            if status == 404:
                self._request('POST', path + '/roles', {'name': name}, expected={201})
        role_path = path + '/roles/' + IDENTITY_ADMIN_ROLE
        status, _ = self._request('GET', role_path, expected={200, 404})
        if status == 404:
            self._request('POST', path + '/roles', {'name': IDENTITY_ADMIN_ROLE,
                'description': 'Manage RokoRAG identity, users and authentication settings'}, expected={201})
        _, clients = self._request('GET', path + '/clients?clientId=realm-management', expected={200})
        if len(clients) != 1:
            raise IdentityBootstrapError('Keycloak realm management client is unavailable.')
        _, permission = self._request('GET', path + '/clients/' + quote(clients[0]['id'], safe='') +
                                      '/roles/realm-admin', expected={200})
        _, composites = self._request('GET', role_path + '/composites', expected={200})
        if permission['id'] not in {role['id'] for role in composites}:
            self._request('POST', role_path + '/composites', [permission], expected={204})
        _, actual = self._request('GET', role_path + '/composites', expected={200})
        if permission['id'] not in {role['id'] for role in actual}:
            raise IdentityBootstrapError('Identity administration permissions could not be verified.')
        if public := os.environ.get('KEYCLOAK_PUBLIC_URL'):
            self.configure_advanced_administration(public)

    def configure_advanced_administration(self, public_url: str, *, backchannel_url: str | None = None) -> None:
        """Own only our broker resources; never copy human credentials or link by email."""
        from shared.public_urls import normalize
        public = normalize('KEYCLOAK_PUBLIC_URL', public_url).rstrip('/')
        internal = (backchannel_url or self.base_url).rstrip('/')
        source = '/admin/realms/rokorag'
        master = '/admin/realms/master'
        alias = 'rokorag-administrators'
        client_name = 'rokorag-master-administration'
        callback = public + '/realms/master/broker/' + alias + '/endpoint'
        lookup = source + '/clients?' + urlencode({'clientId': client_name})
        _, clients = self._request('GET', lookup, expected={200})
        desired = {'clientId': client_name, 'name': 'RokoRAG Advanced identity settings',
            'enabled': True, 'protocol': 'openid-connect', 'publicClient': False,
            'standardFlowEnabled': True, 'directAccessGrantsEnabled': False,
            'serviceAccountsEnabled': False, 'implicitFlowEnabled': False,
            'redirectUris': [callback], 'webOrigins': [], 'fullScopeAllowed': True}
        if not clients:
            self._request('POST', source + '/clients', desired, expected={201})
            _, clients = self._request('GET', lookup, expected={200})
        if len(clients) != 1:
            raise IdentityBootstrapError('Advanced administration client is ambiguous.')
        client_path = source + '/clients/' + quote(clients[0]['id'], safe='')
        self._request('PUT', client_path, desired, expected={204})
        self._ensure_console_role_mapper(quote(clients[0]['id'], safe=''))
        _, credential = self._request('GET', client_path + '/client-secret', expected={200})
        if not credential or not credential.get('value'):
            raise IdentityBootstrapError('Advanced administration client credential is unavailable.')

        # A create-only first-login flow refuses collisions instead of offering
        # account linking/re-authentication against an existing master account.
        flow_alias = 'rokorag-advanced-first-login'
        _, flows = self._request('GET', master + '/authentication/flows', expected={200})
        if not any(f['alias'] == flow_alias for f in flows):
            self._request('POST', master + '/authentication/flows', {
                'alias': flow_alias, 'providerId': 'basic-flow', 'topLevel': True,
                'builtIn': False, 'description': 'Create subject-bound RokoRAG administrators; never link by email'}, expected={201})
        flow_path = master + '/authentication/flows/' + flow_alias + '/executions'
        _, executions = self._request('GET', flow_path, expected={200})
        if not executions:
            self._request('POST', flow_path + '/execution', {'provider': 'idp-create-user-if-unique'}, expected={201})
            _, executions = self._request('GET', flow_path, expected={200})
        if len(executions) != 1 or executions[0].get('providerId') != 'idp-create-user-if-unique':
            raise IdentityBootstrapError('Advanced first-login flow has conflicting customizations.')
        self._request('PUT', flow_path, {'id': executions[0]['id'], 'requirement': 'REQUIRED'}, expected={204})
        provider_path = master + '/identity-provider/instances/' + alias
        provider = {'alias': alias, 'displayName': 'RokoRAG', 'providerId': 'keycloak-oidc',
            'enabled': True, 'trustEmail': False, 'storeToken': False,
            'firstBrokerLoginFlowAlias': flow_alias,
            'config': {'clientId': client_name, 'clientSecret': credential['value'],
                'authorizationUrl': public + '/realms/rokorag/protocol/openid-connect/auth',
                'tokenUrl': internal + '/realms/rokorag/protocol/openid-connect/token',
                'jwksUrl': internal + '/realms/rokorag/protocol/openid-connect/certs',
                'issuer': public + '/realms/rokorag', 'validateSignature': 'true',
                'useJwksUrl': 'true', 'syncMode': 'FORCE', 'defaultScope': 'openid profile email'}}
        status, _ = self._request('GET', provider_path, expected={200, 404})
        self._request('POST' if status == 404 else 'PUT',
            master + '/identity-provider/instances' if status == 404 else provider_path,
            provider, expected={201} if status == 404 else {204})
        for mapper in [
            {'name': 'RokoRAG stable subject', 'identityProviderMapper': 'oidc-username-idp-mapper',
             'config': {'template': 'rokorag.${CLAIM.sub}', 'target': 'LOCAL', 'syncMode': 'IMPORT'}},
            {'name': 'RokoRAG Identity administrator', 'identityProviderMapper': 'keycloak-oidc-role-to-role-idp-mapper',
             'config': {'external.role': IDENTITY_ADMIN_ROLE, 'role': 'admin', 'syncMode': 'FORCE'}}]:
            mapper['identityProviderAlias'] = alias
            _, mappers = self._request('GET', provider_path + '/mappers', expected={200})
            existing = [m for m in mappers if m['name'] == mapper['name']]
            if len(existing) > 1:
                raise IdentityBootstrapError('Advanced administration mapper is ambiguous.')
            self._request('PUT' if existing else 'POST', provider_path + '/mappers' +
                ('/' + quote(existing[0]['id'], safe='') if existing else ''),
                {**mapper, **({'id': existing[0]['id']} if existing else {})}, expected={204} if existing else {201})

        # Override only the admin-console client's browser flow. Other master
        # clients, including host recovery via admin-cli, remain independent.
        browser_alias = 'rokorag-advanced-browser'
        _, flows = self._request('GET', master + '/authentication/flows', expected={200})
        if not any(f['alias'] == browser_alias for f in flows):
            self._request('POST', master + '/authentication/flows/browser/copy',
                          {'newName': browser_alias}, expected={201})
        _, flows = self._request('GET', master + '/authentication/flows', expected={200})
        flow = next(f for f in flows if f['alias'] == browser_alias)
        executions_path = master + '/authentication/flows/' + browser_alias + '/executions'
        _, executions = self._request('GET', executions_path, expected={200})
        redirector = next((e for e in executions if e.get('providerId') == 'identity-provider-redirector'), None)
        if redirector is None:
            raise IdentityBootstrapError('Advanced administration redirector is missing.')
        config = {'alias': 'rokorag-advanced-redirect', 'config': {'defaultProvider': alias}}
        if redirector.get('authenticationConfig'):
            self._request('PUT', master + '/authentication/config/' + redirector['authenticationConfig'], config, expected={204})
        else:
            self._request('POST', master + '/authentication/executions/' + redirector['id'] + '/config', config, expected={201})
        _, admin_clients = self._request('GET', master + '/clients?clientId=security-admin-console', expected={200})
        if len(admin_clients) != 1:
            raise IdentityBootstrapError('Master administration console is unavailable.')
        self._request('PUT', master + '/clients/' + admin_clients[0]['id'],
            {'authenticationFlowBindingOverrides': {'browser': next(
                (f['id'] for f in flows if f['alias'] == 'rokorag-local-mfa'), flow['id'])}}, expected={204})

    def identity_administrator_candidate(self, *, username=None, subject=None) -> dict:
        path = f'/admin/realms/{REALM_NAME}/users'
        if subject is None:
            _, users = self._request('GET', path + '?' + urlencode({'username': username, 'exact': 'true'}), expected={200})
            if len(users) != 1:
                raise IdentityBootstrapError('Select one existing RokoRAG administrator account.')
            subject = users[0]['id']
        _, user = self._request('GET', path + '/' + quote(subject, safe=''), expected={200})
        if not user.get('enabled') or user.get('serviceAccountClientId'):
            raise IdentityBootstrapError('Select an enabled human account for initial administration.')
        return {key: user.get(key, '') for key in ('id', 'username', 'email')}

    def grant_identity_administrator(self, subject: str) -> None:
        self.configure_identity_administration()
        path = f'/admin/realms/{REALM_NAME}'
        desired = []
        for name in sorted(APPLICATION_ROLES):
            _, role = self._request('GET', path + '/roles/' + name, expected={200})
            desired.append(role)
        mapping = path + '/users/' + quote(subject, safe='') + '/role-mappings/realm'
        _, roles = self._request('GET', mapping, expected={200})
        missing = [role for role in desired if role['id'] not in {r['id'] for r in roles}]
        if missing:
            self._request('POST', mapping, missing, expected={204})
        _, actual = self._request('GET', mapping, expected={200})
        if not APPLICATION_ROLES.issubset({r['name'] for r in actual}):
            raise IdentityBootstrapError('The initial administrator roles could not be verified.')


    def local_recovery_inventory(self) -> str:
        realm = f'/admin/realms/{REALM_NAME}'
        status, _ = self._request('GET', realm, expected={200, 404})
        if status == 404:
            return 'empty'
        federated = False
        for path in ('/identity-provider/instances',
                     '/components?' + urlencode({'type': 'org.keycloak.storage.UserStorageProvider'})):
            _, providers = self._request('GET', realm + path, expected={200})
            if not isinstance(providers, list):
                raise IdentityBootstrapError('Unable to check federation configuration.')
            if providers:
                federated = True
        first = 0
        while True:
            _, users = self._request('GET', realm + '/users?' + urlencode({'first': first, 'max': 100}), expected={200})
            if not isinstance(users, list):
                raise IdentityBootstrapError('Unable to check existing accounts.')
            if any(not user.get('serviceAccountClientId') for user in users):
                return 'federated' if federated else 'existing'
            if len(users) < 100:
                return 'federated_empty' if federated else 'empty'
            first += len(users)

    def recovery_account_subject(self, recovery: dict) -> str | None:
        query = urlencode({'username': recovery['username'], 'exact': 'true'})
        _, users = self._request('GET', f'/admin/realms/{REALM_NAME}/users?{query}', expected={200})
        if not users:
            return None
        if len(users) != 1 or users[0].get('attributes', {}).get('rokorag-setup-recovery') != [recovery['marker']]:
            raise IdentityBootstrapError('The recovery username belongs to another account; no roles were granted.')
        return str(users[0]['id'])

    def configure_recovery_marker(self) -> None:
        # Keycloak discards undeclared attributes. Keep this marker admin-only;
        # ordinary users must not be able to claim a pending recovery account.
        path = f'/admin/realms/{REALM_NAME}/users/profile'
        _, profile = self._request('GET', path, expected={200})
        attribute = {'name': 'rokorag-setup-recovery', 'multivalued': False,
                     'permissions': {'view': ['admin'], 'edit': ['admin']}}
        attributes = profile.setdefault('attributes', [])
        existing = next((item for item in attributes if item['name'] == attribute['name']), None)
        if existing == attribute:
            return
        if existing:
            attributes.remove(existing)
        attributes.append(attribute)
        self._request('PUT', path, profile, expected={200})

    def provision_local_administrator(self, local: LocalIdentityInput, *, recovery_marker: str | None = None) -> str:
        users_path = f"/admin/realms/{REALM_NAME}/users"
        query = urlencode({"username": local.username, "exact": "true"})
        _, users = self._request("GET", f"{users_path}?{query}", expected={200})
        if users:
            user_id = str(users[0]["id"])
            if recovery_marker and users[0].get('attributes', {}).get('rokorag-setup-recovery') != [recovery_marker]:
                raise IdentityBootstrapError('Another account now exists. Rerun setup to select it.')
            _, groups = self._request('GET', f"{users_path}/{quote(user_id, safe='')}/groups", expected={200})
            if not any(group.get('path') == '/' + ADMIN_GROUP for group in groups):
                raise IdentityBootstrapError('That username already exists and is not the initial administrator. Choose another username.')
            # A previous create may have succeeded before setup lost its response.
            # Never reset credentials, re-enable an account, or replace MFA on retry.
            return user_id
        else:
            _, _, headers = self._request_with_headers(
                "POST",
                users_path,
                {
                    **({'attributes': {'rokorag-setup-recovery': [recovery_marker]}} if recovery_marker else {}),
                    "username": local.username,
                    "email": local.email,
                    "enabled": True,
                    "emailVerified": False,
                    "requiredActions": ["CONFIGURE_TOTP"],
                    "groups": ['/' + ADMIN_GROUP],
                    "credentials": [{"type": "password", "value": local.temporary_password, "temporary": True}],
                },
                expected={201},
            )
            user_id = headers.get("Location", "").rstrip("/").rsplit("/", 1)[-1]
            if not user_id:
                raise IdentityBootstrapError("Keycloak did not identify the created administrator.")
            return user_id


    def provision_enterprise_oidc(self, enterprise: EnterpriseOidcInput) -> str:
        discovery_url = enterprise.issuer_url.rstrip("/") + "/.well-known/openid-configuration"
        discovery = self._public_json(discovery_url)
        discovered_issuer = str(discovery.get("issuer") or "").rstrip("/")
        if discovered_issuer != enterprise.issuer_url.rstrip("/"):
            raise IdentityBootstrapError("The OIDC discovery issuer does not match the configured issuer.")
        required = ("authorization_endpoint", "token_endpoint", "jwks_uri")
        if any(not discovery.get(key) for key in required):
            raise IdentityBootstrapError("The OIDC discovery document is missing required endpoints.")

        alias = enterprise.provider_alias
        provider = {
            "alias": alias,
            "displayName": "Enterprise sign-in",
            "providerId": "oidc",
            "enabled": True,
            "trustEmail": False,
            "storeToken": False,
            "addReadTokenRoleOnCreate": False,
            "firstBrokerLoginFlowAlias": "first broker login",
            "config": {
                "clientId": enterprise.client_id,
                "clientSecret": enterprise.client_secret,
                "issuer": discovered_issuer,
                "authorizationUrl": str(discovery["authorization_endpoint"]),
                "tokenUrl": str(discovery["token_endpoint"]),
                "jwksUrl": str(discovery["jwks_uri"]),
                "userInfoUrl": str(discovery.get("userinfo_endpoint") or ""),
                "useJwksUrl": "true",
                "defaultScope": "openid profile email",
                "syncMode": "FORCE",
            },
        }
        path = f"/admin/realms/{REALM_NAME}/identity-provider/instances"
        status, _ = self._request("GET", f"{path}/{quote(alias, safe='')}", expected={200, 404})
        if status == 404:
            self._request("POST", path, provider, expected={201})
        else:
            self._request("PUT", f"{path}/{quote(alias, safe='')}", provider, expected={204})

        mapper = {
            "name": "enterprise-administrators",
            "identityProviderAlias": alias,
            "identityProviderMapper": "oidc-advanced-group-idp-mapper",
            "config": {
                "claims": json.dumps(
                    [{"key": enterprise.administrator_claim, "value": enterprise.administrator_claim_value}],
                    separators=(",", ":"),
                ),
                "syncMode": "FORCE",
                "are.claim.values.regex": "false",
                "group": f"/{ADMIN_GROUP}",
            },
        }
        mapper_path = f"{path}/{quote(alias, safe='')}/mappers"
        _, mappers = self._request("GET", mapper_path, expected={200})
        existing = next((item for item in mappers if item.get("name") == mapper["name"]), None)
        if existing:
            self._request(
                "PUT",
                f"{mapper_path}/{quote(str(existing['id']), safe='')}",
                mapper,
                expected={204},
            )
        else:
            self._request("POST", mapper_path, mapper, expected={200, 201, 204})
        return discovered_issuer

    def _ensure_console_client(self, console_public_url: str, client_secret: str) -> None:
        origin = console_public_url.rstrip("/")
        path = f"/admin/realms/{REALM_NAME}/clients"
        query = urlencode({"clientId": CONSOLE_CLIENT_ID})
        _, clients = self._request("GET", f"{path}?{query}", expected={200})
        representation = {
            "clientId": CONSOLE_CLIENT_ID,
            "name": "RokoRAG Console",
            "enabled": True,
            "protocol": "openid-connect",
            "publicClient": False,
            "secret": client_secret,
            "standardFlowEnabled": True,
            "directAccessGrantsEnabled": False,
            "serviceAccountsEnabled": False,
            "redirectUris": [f"{origin}/auth/callback"],
            "webOrigins": [origin],
            "attributes": {
                "post.logout.redirect.uris": f"{origin}/*",
                "login_theme": "console-login",
                "pkce.code.challenge.method": "S256",
                "access.token.lifespan": "60",
            },
            "defaultClientScopes": ["web-origins", "acr", "roles", "profile", "basic", "email"],
        }
        if clients:
            client_id = quote(str(clients[0]["id"]), safe="")
            self._request("PUT", f"{path}/{client_id}", representation, expected={204})
        else:
            self._request("POST", path, representation, expected={201})
            _, clients = self._request("GET", f"{path}?{query}", expected={200})
            if not clients:
                raise IdentityBootstrapError(
                    "Keycloak did not identify the created Console client."
                )
            client_id = quote(str(clients[0]["id"]), safe="")
        self._ensure_console_role_mapper(client_id)
        self._ensure_api_audience(client_id)

    def provision_personal_client(self, provider: str, origin: str, client_secret: str) -> str:
        """A distinct OIDC client for Personal grants, with one exact callback."""
        from console.services.personal_authorization import APPROVAL_ROLE
        if provider not in {'claude', 'openai', 'direct'}:
            raise IdentityBootstrapError('Unknown chat provider.')
        parsed = urlparse(origin)
        if (parsed.scheme != 'https' or not parsed.netloc or parsed.username or parsed.password
                or parsed.path or parsed.query or parsed.fragment):
            raise IdentityBootstrapError('Personal sign-in requires a configured HTTPS origin.')
        role_path = f'/admin/realms/{REALM_NAME}/roles/{APPROVAL_ROLE}'
        status, role = self._request('GET', role_path, expected={200, 404})
        if status == 404:
            self._request('POST', f'/admin/realms/{REALM_NAME}/roles',
                          {'name': APPROVAL_ROLE, 'description': 'Authorize Personal access using the configured Windows service account'}, expected={201})
            _, role = self._request('GET', role_path, expected={200})
        # Personal's initial administrators are the installation's approvers.
        # This is called only after verifying standalone identity mode.
        _, groups = self._request('GET', f'/admin/realms/{REALM_NAME}/groups?' +
                                  urlencode({'search': ADMIN_GROUP, 'exact': 'true'}), expected={200})
        group = next((g for g in groups if g.get('name') == ADMIN_GROUP), None)
        if group is None:
            raise IdentityBootstrapError('The Personal administrator group is unavailable.')
        if status == 404:
            self._request('POST', f'/admin/realms/{REALM_NAME}/groups/{quote(str(group["id"]), safe="")}/role-mappings/realm',
                          [role], expected={204})
        name = 'rokorag-personal-' + provider
        path = f'/admin/realms/{REALM_NAME}/clients'
        lookup = path + '?' + urlencode({'clientId': name})
        _, clients = self._request('GET', lookup, expected={200})
        representation = dict(clientId=name, name='RokoRAG Personal ' + provider, enabled=True,
            protocol='openid-connect', publicClient=False, secret=client_secret,
            standardFlowEnabled=True, directAccessGrantsEnabled=False, serviceAccountsEnabled=False,
            consentRequired=False, redirectUris=[origin + '/personal/callback'], webOrigins=[],
            attributes={'pkce.code.challenge.method': 'S256'},
            defaultClientScopes=['roles', 'profile', 'basic', 'email'])
        if clients:
            self._request('PUT', path + '/' + quote(str(clients[0]['id']), safe=''), representation, expected={204})
        else:
            self._request('POST', path, representation, expected={201})
            _, clients = self._request('GET', lookup, expected={200})
        if not clients:
            raise IdentityBootstrapError('Personal sign-in client provisioning failed.')
        self._ensure_console_role_mapper(quote(str(clients[0]['id']), safe=''))
        return name

    def _ensure_console_role_mapper(self, client_id: str) -> None:
        path = (
            f"/admin/realms/{REALM_NAME}/clients/{client_id}"
            "/protocol-mappers/models"
        )
        _, mappers = self._request("GET", path, expected={200})
        representation = {
            "name": "RokoRAG realm roles in ID token",
            "protocol": "openid-connect",
            "protocolMapper": "oidc-usermodel-realm-role-mapper",
            "consentRequired": False,
            "config": {
                "claim.name": "realm_access.roles",
                "jsonType.label": "String",
                "multivalued": "true",
                "id.token.claim": "true",
                "access.token.claim": "true",
                "userinfo.token.claim": "false",
                "introspection.token.claim": "false",
            },
        }
        existing = next(
            (mapper for mapper in mappers if mapper.get("name") == representation["name"]),
            None,
        )
        if existing:
            existing_id = str(existing["id"])
            mapper_id = quote(existing_id, safe="")
            representation = {**representation, "id": existing_id}
            self._request("PUT", f"{path}/{mapper_id}", representation, expected={204})
        else:
            self._request("POST", path, representation, expected={201})

    def _ensure_api_audience(self, client_id: str) -> None:
        path = f'/admin/realms/{REALM_NAME}/clients/{client_id}/protocol-mappers/models'
        _, existing = self._request('GET', path, expected={200})
        mapper = {'name': 'RokoRAG API audience', 'protocol': 'openid-connect',
                  'protocolMapper': 'oidc-audience-mapper',
                  'config': {'included.custom.audience': API_AUDIENCE,
                             'access.token.claim': 'true', 'id.token.claim': 'false'}}
        current = next((m for m in existing if m.get('name') == mapper['name']), None)
        if current:
            self._request('PUT', path + '/' + quote(current['id'], safe=''),
                          {**mapper, 'id': current['id']}, expected={204})
        else:
            self._request('POST', path, mapper, expected={201})

    def _ensure_gateway_client(self, gateway_public_url: str, client_secret: str) -> None:
        origin = gateway_public_url.rstrip("/")
        path = f"/admin/realms/{REALM_NAME}/clients"
        query = urlencode({"clientId": GATEWAY_CLIENT_ID})
        _, clients = self._request("GET", f"{path}?{query}", expected={200})
        representation = {
            "clientId": GATEWAY_CLIENT_ID,
            "name": "RokoRAG authentication gateway",
            "enabled": True,
            "protocol": "openid-connect",
            "publicClient": False,
            "secret": client_secret,
            "standardFlowEnabled": True,
            "directAccessGrantsEnabled": False,
            "serviceAccountsEnabled": False,
            "redirectUris": [f"{origin}/oauth2/callback"],
            "webOrigins": [origin],
            "attributes": {
                "post.logout.redirect.uris": f"{origin}/*",
                "pkce.code.challenge.method": "S256",
                "access.token.lifespan": "60",
            },
            "defaultClientScopes": [
                "web-origins",
                "acr",
                "roles",
                "profile",
                "basic",
                "email",
            ],
        }
        if clients:
            client_id = quote(str(clients[0]["id"]), safe="")
            self._request("PUT", f"{path}/{client_id}", representation, expected={204})
        else:
            self._request("POST", path, representation, expected={201})
            _, clients = self._request("GET", f"{path}?{query}", expected={200})
            if not clients:
                raise IdentityBootstrapError(
                    "Keycloak did not identify the created authentication gateway client."
                )
            client_id = quote(str(clients[0]["id"]), safe="")
        self._ensure_gateway_mappers(client_id)

    def _ensure_gateway_mappers(self, client_id: str) -> None:
        path = (
            f"/admin/realms/{REALM_NAME}/clients/{client_id}"
            "/protocol-mappers/models"
        )
        _, existing = self._request("GET", path, expected={200})
        representations = [
            {
                "name": "RokoRAG gateway realm roles",
                "protocol": "openid-connect",
                "protocolMapper": "oidc-usermodel-realm-role-mapper",
                "consentRequired": False,
                "config": {
                    "claim.name": "realm_access.roles",
                    "jsonType.label": "String",
                    "multivalued": "true",
                    "id.token.claim": "true",
                    "access.token.claim": "true",
                    "userinfo.token.claim": "false",
                    "introspection.token.claim": "true",
                },
            },
            {
                "name": "RokoRAG gateway audience",
                "protocol": "openid-connect",
                "protocolMapper": "oidc-audience-mapper",
                "consentRequired": False,
                "config": {
                    "included.client.audience": GATEWAY_CLIENT_ID,
                    "id.token.claim": "true",
                    "access.token.claim": "true",
                    "introspection.token.claim": "true",
                },
            },
        ]
        for representation in representations:
            mapper = next(
                (
                    item
                    for item in existing
                    if item.get("name") == representation["name"]
                ),
                None,
            )
            if mapper:
                existing_id = str(mapper["id"])
                mapper_id = quote(existing_id, safe="")
                representation = {**representation, "id": existing_id}
                self._request(
                    "PUT", f"{path}/{mapper_id}", representation, expected={204}
                )
            else:
                self._request("POST", path, representation, expected={201})

    def _ensure_bifrost_client(self, bifrost_public_url: str, client_secret: str) -> None:
        origin = bifrost_public_url.rstrip("/")
        path = f"/admin/realms/{REALM_NAME}/clients"
        query = urlencode({"clientId": BIFROST_CLIENT_ID})
        _, clients = self._request("GET", f"{path}?{query}", expected={200})
        representation = {
            "clientId": BIFROST_CLIENT_ID,
            "name": "RokoRAG BiFrost",
            "enabled": True,
            "protocol": "openid-connect",
            "publicClient": False,
            "secret": client_secret,
            "standardFlowEnabled": True,
            "directAccessGrantsEnabled": False,
            "serviceAccountsEnabled": False,
            "redirectUris": [f"{origin}/sso/callback"],
            "webOrigins": [origin],
            "attributes": {
                "post.logout.redirect.uris": f"{origin}/*",
                "pkce.code.challenge.method": "S256",
                "access.token.lifespan": "60",
            },
            "defaultClientScopes": [
                "web-origins",
                "acr",
                "roles",
                "profile",
                "basic",
                "email",
            ],
        }
        if clients:
            client_id = quote(str(clients[0]["id"]), safe="")
            self._request("PUT", f"{path}/{client_id}", representation, expected={204})
        else:
            self._request("POST", path, representation, expected={201})
            _, clients = self._request("GET", f"{path}?{query}", expected={200})
            if not clients:
                raise IdentityBootstrapError(
                    "Keycloak did not identify the created BiFrost client."
                )
            client_id = quote(str(clients[0]["id"]), safe="")
        self._ensure_bifrost_role_mapper(client_id)

    def _ensure_bifrost_role_mapper(self, client_id: str) -> None:
        path = (
            f"/admin/realms/{REALM_NAME}/clients/{client_id}"
            "/protocol-mappers/models"
        )
        _, mappers = self._request("GET", path, expected={200})
        representation = {
            "name": "RokoRAG BiFrost realm roles",
            "protocol": "openid-connect",
            "protocolMapper": "oidc-usermodel-realm-role-mapper",
            "consentRequired": False,
            "config": {
                "claim.name": "realm_access.roles",
                "jsonType.label": "String",
                "multivalued": "true",
                "id.token.claim": "true",
                "access.token.claim": "true",
                "userinfo.token.claim": "true",
                "introspection.token.claim": "true",
            },
        }
        existing = next(
            (mapper for mapper in mappers if mapper.get("name") == representation["name"]),
            None,
        )
        if existing:
            existing_id = str(existing["id"])
            mapper_id = quote(existing_id, safe="")
            representation = {**representation, "id": existing_id}
            self._request("PUT", f"{path}/{mapper_id}", representation, expected={204})
        else:
            self._request("POST", path, representation, expected={201})

    def _find_group_id(self, group_name: str) -> str:
        query = urlencode({"search": group_name, "exact": "true"})
        _, groups = self._request(
            "GET", f"/admin/realms/{REALM_NAME}/groups?{query}", expected={200}
        )
        for group in groups:
            if group.get("name") == group_name:
                return str(group["id"])
        raise IdentityBootstrapError(f"The required Keycloak group {group_name!r} is missing.")

    def _token(self) -> str:
        if self._access_token and time.monotonic() < self._token_expires_at:
            return self._access_token
        if self.client_id:
            credentials = {'grant_type': 'client_credentials', 'client_id': self.client_id,
                           'client_secret': self.client_secret}
        elif self.admin_username and self.admin_password:
            credentials = {
                "grant_type": "password",
                "client_id": "admin-cli",
                "username": self.admin_username,
                "password": self.admin_password,
            }
        else:
            raise IdentityBootstrapError('Identity maintenance requires the deployment host.')
        body = urlencode(credentials).encode()
        request = Request(
            f"{self.base_url}/realms/master/protocol/openid-connect/token",
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        payload = self._open_json(request, "Keycloak rejected the temporary setup administrator.")
        token = str(payload.get("access_token") or "")
        if not token:
            raise IdentityBootstrapError("Keycloak did not return a setup access token.")
        self._access_token = token
        self._token_expires_at = time.monotonic() + max(0, int(payload.get('expires_in', 60)) - 10)
        return token

    def _request(
        self,
        method: str,
        path: str,
        data: dict[str, Any] | None = None,
        *,
        expected: set[int],
    ) -> tuple[int, Any]:
        status, payload, _ = self._request_with_headers(method, path, data, expected=expected)
        return status, payload

    def _request_with_headers(
        self,
        method: str,
        path: str,
        data: dict[str, Any] | None = None,
        *,
        expected: set[int],
    ) -> tuple[int, Any, Any]:
        body = json.dumps(data).encode() if data is not None else None
        request = Request(
            f"{self.base_url}{path}",
            data=body,
            headers={
                "Authorization": f"Bearer {self._token()}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method=method,
        )
        try:
            with self.opener(request, timeout=self.timeout_seconds) as response:
                status = int(response.status)
                raw = response.read()
                headers = response.headers
        except HTTPError as error:
            if error.code in expected:
                return error.code, None, error.headers
            raise IdentityBootstrapError(
                f"Keycloak rejected an identity configuration operation (HTTP {error.code})."
            ) from error
        except (URLError, TimeoutError) as error:
            raise IdentityBootstrapError("Keycloak is unavailable during identity setup.") from error
        if status not in expected:
            raise IdentityBootstrapError(
                f"Keycloak returned an unexpected response during setup (HTTP {status})."
            )
        payload = json.loads(raw) if raw else None
        return status, payload, headers

    def _public_json(self, url: str) -> dict[str, Any]:
        request = Request(url, headers={"Accept": "application/json"})
        return self._open_json(request, "Unable to read the OIDC discovery document.")

    def _open_json(self, request: Request, message: str) -> dict[str, Any]:
        try:
            with self.opener(request, timeout=self.timeout_seconds) as response:
                payload = json.loads(response.read())
        except (HTTPError, URLError, TimeoutError, ValueError, json.JSONDecodeError) as error:
            raise IdentityBootstrapError(message) from error
        if not isinstance(payload, dict):
            raise IdentityBootstrapError(message)
        return payload


class IdentityBootstrapService:
    def __init__(
        self,
        repository: IdentityBootstrapRepository,
        keycloak: KeycloakAdminClient,
        *,
        environment: str,
        console_public_url: str,
        console_client_secret: str,
        gateway_public_url: str = "",
        gateway_client_secret: str = "",
        bifrost_public_url: str = "",
        bifrost_client_secret: str = "",
    ) -> None:
        self.repository = repository
        self.keycloak = keycloak
        self.environment = environment.lower()
        self.console_public_url = console_public_url
        self.console_client_secret = console_client_secret
        self.gateway_public_url = gateway_public_url
        self.gateway_client_secret = gateway_client_secret
        self.bifrost_public_url = bifrost_public_url
        self.bifrost_client_secret = bifrost_client_secret

    @classmethod
    def from_environment(cls) -> IdentityBootstrapService:
        from shared.public_urls import from_environment
        return cls(
            IdentityBootstrapRepository(os.environ["DATABASE_URL"]),
            KeycloakAdminClient(
                os.environ.get("KEYCLOAK_URL", "http://keycloak:8080"),
                os.environ.get("KEYCLOAK_BOOTSTRAP_ADMIN_USERNAME", ""),
                os.environ.get("KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD", ""),
                client_id=os.environ.get('ROKORAG_MAINTENANCE_CLIENT_ID'),
                client_secret=os.environ.get('ROKORAG_MAINTENANCE_CLIENT_SECRET'),
            ),
            environment=os.environ.get("APP_ENV", "development"),
            console_public_url=from_environment("CONSOLE_PUBLIC_URL"),
            console_client_secret=os.environ.get("CONSOLE_OIDC_CLIENT_SECRET", ""),
            gateway_public_url=from_environment("OAUTH2_PROXY_PUBLIC_URL"),
            gateway_client_secret=os.environ.get("OAUTH2_PROXY_CLIENT_SECRET", ""),
            bifrost_public_url=from_environment("BIFROST_PUBLIC_URL"),
            bifrost_client_secret=environment_value("BIFROST_OIDC_CLIENT_SECRET"),
        )

    def get_state(self) -> IdentityBootstrapState:
        return self.repository.get()

    def complete_after_verified_administrator(self, subject: str) -> IdentityBootstrapState:
        state = self.get_state()
        if state.initial_identity_subject and state.initial_identity_subject != subject:
            raise IdentityBootstrapError('Sign in with the selected initial administrator.')
        if state.status == 'awaiting_login_verification':
            # Console holds no Keycloak access, so it can only record the selected
            # subject; the host maintenance job performs the actual role grant.
            self.repository.record_selected_administrator(subject)
        return self.repository.complete_after_verified_administrator()

    def record_verified_login(self, subject: str) -> None:
        """Mark retirement eligibility. Never blocks or fails a verified sign-in."""
        self.repository.record_verified_login(subject)

    def recover_empty_local(self, values: LocalIdentityInput) -> IdentityBootstrapState:
        self._validate_local(values)
        with _CONFIGURE_LOCK:
            if self.get_state().identity_mode != 'local' or self.keycloak.local_recovery_inventory() != 'empty':
                raise IdentityBootstrapError('Local account recovery is no longer eligible. Rerun setup.')
            self.keycloak.configure_identity_administration()
            self.keycloak.configure_recovery_marker()
            marker = str(uuid4())
            self.repository.begin_local_recovery(values.username, marker)
            subject = self.keycloak.provision_local_administrator(values, recovery_marker=marker)
            self.repository.grant_initial_identity_administrator(self.keycloak, subject)
            return self.repository.save(status='awaiting_login_verification', identity_mode='local')

    def configure_local(self, values: LocalIdentityInput) -> IdentityBootstrapState:
        self._validate_local(values)
        with _CONFIGURE_LOCK:
            self._ensure_not_complete()
            self.repository.save(status="configuring", identity_mode="local")
            try:
                self.keycloak.provision_base_realm(
                    self.console_public_url,
                    self.console_client_secret,
                    self.gateway_public_url,
                    self.gateway_client_secret,
                    self.bifrost_public_url,
                    self.bifrost_client_secret,
                )
                subject = self.keycloak.provision_local_administrator(values)
                self.repository.grant_initial_identity_administrator(self.keycloak, subject)
            except IdentityBootstrapError as error:
                self.repository.save(
                    status="failed", identity_mode="local", last_error=str(error)
                )
                raise
            state = self.repository.save(
                status="awaiting_login_verification", identity_mode="local"
            )
            return state

    def configure_enterprise(self, values: EnterpriseOidcInput) -> IdentityBootstrapState:
        normalized = self._validate_enterprise(values)
        with _CONFIGURE_LOCK:
            self._ensure_not_complete()
            self.repository.save(
                status="configuring",
                identity_mode="enterprise_oidc",
                issuer_url=normalized.issuer_url,
                provider_alias=normalized.provider_alias,
                administrator_claim=normalized.administrator_claim,
                administrator_claim_value=normalized.administrator_claim_value,
            )
            try:
                self.keycloak.provision_base_realm(
                    self.console_public_url,
                    self.console_client_secret,
                    self.gateway_public_url,
                    self.gateway_client_secret,
                    self.bifrost_public_url,
                    self.bifrost_client_secret,
                )
                issuer = self.keycloak.provision_enterprise_oidc(normalized)
            except IdentityBootstrapError as error:
                self.repository.save(
                    status="failed",
                    identity_mode="enterprise_oidc",
                    issuer_url=normalized.issuer_url,
                    provider_alias=normalized.provider_alias,
                    administrator_claim=normalized.administrator_claim,
                    administrator_claim_value=normalized.administrator_claim_value,
                    last_error=str(error),
                )
                raise
            state = self.repository.save(
                status="awaiting_login_verification",
                identity_mode="enterprise_oidc",
                issuer_url=issuer,
                provider_alias=normalized.provider_alias,
                administrator_claim=normalized.administrator_claim,
                administrator_claim_value=normalized.administrator_claim_value,
            )
            return state

    def configure_no_auth(self) -> IdentityBootstrapState:
        raise IdentityBootstrapError("Sign-in is required for every installation. Select Keycloak local users or organizational sign-in.")

    def _ensure_not_complete(self) -> None:
        state = self.repository.get()
        if state.status == 'awaiting_login_verification' or not state.setup_required:
            raise IdentityBootstrapError("Identity setup has already been provisioned. Sign in with the existing account.")

    @staticmethod
    def _validate_local(values: LocalIdentityInput) -> None:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{2,63}", values.username):
            raise IdentityBootstrapError(
                "The administrator username must be 3-64 letters, numbers, dots, dashes, or underscores."
            )
        parsed_email = parseaddr(values.email)[1]
        if parsed_email != values.email or "@" not in parsed_email:
            raise IdentityBootstrapError("Enter a valid administrator email address.")
        if len(values.temporary_password) < 14:
            raise IdentityBootstrapError("The temporary password must contain at least 14 characters.")

    def _validate_enterprise(self, values: EnterpriseOidcInput) -> EnterpriseOidcInput:
        issuer = values.issuer_url.strip().rstrip("/")
        parsed = urlparse(issuer)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.query or parsed.fragment:
            raise IdentityBootstrapError("Enter a valid OIDC issuer URL without a query or fragment.")
        if parsed.scheme != "https" and self.environment not in {"development", "dev", "test"}:
            raise IdentityBootstrapError("Production OIDC issuers must use HTTPS.")
        if not values.client_id.strip() or not values.client_secret.strip():
            raise IdentityBootstrapError("The upstream OIDC client ID and secret are required.")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", values.administrator_claim.strip()):
            raise IdentityBootstrapError("Enter a valid administrator claim name.")
        if not values.administrator_claim_value.strip():
            raise IdentityBootstrapError("Enter the claim value that identifies administrators.")
        if not re.fullmatch(r"[a-z0-9-]{1,32}", values.provider_alias):
            raise IdentityBootstrapError("The identity-provider alias is invalid.")
        return EnterpriseOidcInput(
            issuer_url=issuer,
            client_id=values.client_id.strip(),
            client_secret=values.client_secret.strip(),
            administrator_claim=values.administrator_claim.strip(),
            administrator_claim_value=values.administrator_claim_value.strip(),
            provider_alias=values.provider_alias,
        )
