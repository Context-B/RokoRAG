# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from dataclasses import dataclass, replace
from uuid import uuid4
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import jwt
import psycopg

from console.services.identity_bootstrap_service import CONSOLE_CLIENT_ID, REALM_NAME
from shared.permissions import IDENTITY_ADMIN_ROLE, PIPELINE_ADMIN_ROLE, INDEXING_ADMIN_ROLE, API_AUDIENCE, AUTHORIZATION_MAX_AGE


LOGIN_LIFETIME_SECONDS = 10 * 60
SESSION_LIFETIME_SECONDS = 12 * 60 * 60
SESSION_IDLE_SECONDS = 30 * 60
ALLOWED_SIGNING_ALGORITHMS = ["RS256"]


class OidcAuthError(RuntimeError):
    """Raised when an OIDC login or Console session cannot be trusted."""


class OidcUnavailableError(OidcAuthError):
    """Authorization infrastructure cannot currently validate access."""


@dataclass(frozen=True, slots=True)
class Principal:
    subject: str
    username: str
    email: str | None
    roles: frozenset[str]
    issuer: str = ""
    audit_session_id: str = ""

    @property
    def is_pipeline_administrator(self) -> bool:
        return PIPELINE_ADMIN_ROLE in self.roles

    @property
    def is_indexing_administrator(self) -> bool:
        return INDEXING_ADMIN_ROLE in self.roles

    @property
    def is_identity_administrator(self) -> bool:
        return IDENTITY_ADMIN_ROLE in self.roles


@dataclass(frozen=True, slots=True)
class LoginStart:
    authorization_url: str
    transaction_token: str


@dataclass(frozen=True, slots=True)
class LoginResult:
    principal: Principal
    session_token: str
    csrf_token: str
    return_to: str
    fresh_authentication: bool = False


@dataclass(frozen=True, slots=True)
class VerifiedLogin:
    """Verified identity without granting a Console or document session."""
    principal: Principal
    return_to: str
    refresh_token: str = ""
    authorization_expires_at: float = 0
    fresh_authentication: bool = False


@dataclass(frozen=True, slots=True)
class LoginTransaction:
    nonce: str
    pkce_verifier: str
    return_to: str
    require_fresh: bool = False
    required_role: str | None = None
    started_at: int = 0


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _safe_return_to(value: str) -> str:
    # Browsers normalize backslashes and controls in redirects. Only local paths
    # without those ambiguous forms may survive a login transaction.
    return value if (value.startswith("/") and not value.startswith("//")
                     and '\\' not in value and not any(ord(c) < 32 or ord(c) == 127 for c in value)) else "/"


class OidcSessionRepository:
    def __init__(self, database_url: str) -> None:
        self.database_url = database_url

    def create_login(
        self,
        transaction_token: str,
        state: str,
        nonce: str,
        pkce_verifier: str,
        return_to: str,
        *, require_fresh: bool = False, required_role: str | None = None,
    ) -> None:
        query = """
            INSERT INTO admin.oidc_login_transactions (
                transaction_hash, state_hash, nonce, pkce_verifier,
                return_to, expires_at, require_fresh, required_role
            )
            VALUES (%s, %s, %s, %s, %s, now() + make_interval(secs => %s), %s, %s)
        """
        try:
            with psycopg.connect(self.database_url) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "DELETE FROM admin.oidc_login_transactions WHERE expires_at <= now()"
                    )
                    cursor.execute(
                        query,
                        (
                            _digest(transaction_token),
                            _digest(state),
                            nonce,
                            pkce_verifier,
                            _safe_return_to(return_to),
                            LOGIN_LIFETIME_SECONDS,
                            require_fresh, required_role,
                        ),
                    )
        except psycopg.Error as error:
            raise OidcAuthError("Unable to begin the Console sign-in transaction.") from error

    def consume_login(self, transaction_token: str, state: str) -> LoginTransaction:
        query = """
            DELETE FROM admin.oidc_login_transactions
            WHERE transaction_hash = %s
              AND state_hash = %s
              AND expires_at > now()
            RETURNING nonce, pkce_verifier, return_to, require_fresh, required_role,
                      extract(epoch from created_at)::bigint
        """
        try:
            with psycopg.connect(self.database_url) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(query, (_digest(transaction_token), _digest(state)))
                    row = cursor.fetchone()
        except psycopg.Error as error:
            raise OidcAuthError("Unable to validate the Console sign-in transaction.") from error
        if row is None:
            raise OidcAuthError("The sign-in transaction is invalid, expired, or already used.")
        return LoginTransaction(str(row[0]), str(row[1]), str(row[2]), bool(row[3]), row[4], int(row[5]))

    def create_session(self, principal: Principal, refresh_token: str, authorization_expires_at: float) -> tuple[str, str]:
        session_token = secrets.token_urlsafe(48)
        csrf_token = secrets.token_urlsafe(32)
        query = """
            INSERT INTO admin.console_sessions (
                session_hash, subject, username, email, roles, csrf_hash, expires_at, identity_issuer, audit_session_id, refresh_token, authorization_expires_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, now() + make_interval(secs => %s), %s, %s, %s, LEAST(to_timestamp(%s), now() + interval '60 seconds'))
        """
        try:
            with psycopg.connect(self.database_url) as connection:
                with connection.cursor() as cursor:
                    cursor.execute("DELETE FROM admin.console_sessions WHERE expires_at <= now()")
                    cursor.execute(
                        query,
                        (
                            _digest(session_token),
                            principal.subject,
                            principal.username,
                            principal.email,
                            sorted(principal.roles),
                            _digest(csrf_token),
                            SESSION_LIFETIME_SECONDS,
                            principal.issuer,
                            principal.audit_session_id,
                            refresh_token, authorization_expires_at,
                        ),
                    )
        except psycopg.Error as error:
            raise OidcAuthError("Unable to create the Console session.") from error
        return session_token, csrf_token

    def get_principal(self, session_token: str, refresh) -> Principal | None:
        if not session_token:
            return None
        try:
            with psycopg.connect(self.database_url, connect_timeout=5) as connection:
                # Hold the row lock through token rotation: concurrent requests use
                # the newly committed credentials rather than rotating twice.
                row = connection.execute("""
                    SELECT subject, username, email, roles, identity_issuer, audit_session_id,
                           refresh_token, authorization_expires_at, authorization_expires_at > now()
                    FROM admin.console_sessions WHERE session_hash=%s AND expires_at>now()
                    AND last_seen_at>now()-make_interval(secs => %s) FOR UPDATE
                """, (_digest(session_token), SESSION_IDLE_SECONDS)).fetchone()
                if row is None:
                    return None
                principal = Principal(str(row[0]), str(row[1]), row[2], frozenset(row[3]), str(row[4]), str(row[5]))
                if not row[8]:
                    try:
                        updated, credentials, expires_at = refresh(row[6])
                        if updated.subject != principal.subject or updated.issuer != principal.issuer:
                            raise OidcAuthError('The refreshed identity does not match this session.')
                    except OidcUnavailableError:
                        raise
                    except OidcAuthError:
                        connection.execute('DELETE FROM admin.console_sessions WHERE session_hash=%s', (_digest(session_token),))
                        return None
                    principal = replace(updated, audit_session_id=principal.audit_session_id)
                    connection.execute("""UPDATE admin.console_sessions SET username=%s, email=%s,
                        roles=%s, refresh_token=%s, authorization_expires_at=LEAST(to_timestamp(%s), now() + interval '60 seconds')
                        WHERE session_hash=%s""", (principal.username, principal.email, sorted(principal.roles),
                                                 credentials, expires_at, _digest(session_token)))
                connection.execute('UPDATE admin.console_sessions SET last_seen_at=now() WHERE session_hash=%s',
                                   (_digest(session_token),))
                return principal
        except psycopg.Error as error:
            raise OidcUnavailableError('Unable to validate the Console session.') from error

    def csrf_is_valid(self, session_token: str, csrf_token: str) -> bool:
        if not session_token or not csrf_token:
            return False
        try:
            with psycopg.connect(self.database_url) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT csrf_hash FROM admin.console_sessions "
                        "WHERE session_hash = %s AND expires_at > now() "
                        "AND last_seen_at > now() - interval '30 minutes'",
                        (_digest(session_token),),
                    )
                    row = cursor.fetchone()
        except psycopg.Error as error:
            raise OidcAuthError("Unable to validate the Console request token.") from error
        return row is not None and hmac.compare_digest(str(row[0]), _digest(csrf_token))

    def delete_session(self, session_token: str) -> None:
        if not session_token:
            return
        try:
            with psycopg.connect(self.database_url) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "DELETE FROM admin.console_sessions WHERE session_hash = %s",
                        (_digest(session_token),),
                    )
        except psycopg.Error as error:
            raise OidcAuthError("Unable to close the Console session.") from error

    def record_initial_identity_grant(self, session_token: str, subject: str) -> None:
        try:
            with psycopg.connect(self.database_url) as connection:
                connection.execute('UPDATE admin.console_sessions SET authorization_expires_at=now() '
                                   'WHERE session_hash=%s AND subject=%s', (_digest(session_token), subject))
        except psycopg.Error as error:
            raise OidcAuthError('Unable to refresh session permissions. Sign in again.') from error


class OidcAuthService:
    def __init__(
        self,
        repository: OidcSessionRepository,
        *,
        keycloak_internal_url: str,
        keycloak_public_url: str,
        console_public_url: str,
        client_secret: str,
        client_id: str = CONSOLE_CLIENT_ID,
        callback_path: str = "/auth/callback",
        opener: Callable[..., Any] = urlopen,
    ) -> None:
        self.repository = repository
        self.keycloak_internal_url = keycloak_internal_url.rstrip("/")
        self.keycloak_public_url = keycloak_public_url.rstrip("/")
        self.console_public_url = console_public_url.rstrip("/")
        self.client_secret = client_secret
        self.client_id = client_id
        if _safe_return_to(callback_path) != callback_path or '?' in callback_path or '#' in callback_path:
            raise ValueError("Invalid login callback path.")
        self.callback_uri = self.console_public_url + callback_path
        self.opener = opener

    @classmethod
    def from_environment(cls) -> OidcAuthService:
        from shared.public_urls import from_environment
        return cls(
            OidcSessionRepository(os.environ["DATABASE_URL"]),
            keycloak_internal_url=os.environ.get("KEYCLOAK_URL", "http://keycloak:8080"),
            keycloak_public_url=from_environment("KEYCLOAK_PUBLIC_URL"),
            console_public_url=from_environment("CONSOLE_PUBLIC_URL"),
            client_secret=os.environ["CONSOLE_OIDC_CLIENT_SECRET"],
        )

    @property
    def issuer(self) -> str:
        return f"{self.keycloak_public_url}/realms/{REALM_NAME}"

    @property
    def internal_realm_url(self) -> str:
        return f"{self.keycloak_internal_url}/realms/{REALM_NAME}"

    def begin_login(self, return_to: str = "/", *, require_fresh: bool = False,
                    required_role: str | None = None) -> LoginStart:
        transaction_token = secrets.token_urlsafe(32)
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        self.repository.create_login(
            transaction_token, state, nonce, verifier, _safe_return_to(return_to),
            require_fresh=require_fresh, required_role=required_role,
        )
        query = urlencode(
            {
                "client_id": self.client_id,
                "redirect_uri": self.callback_uri,
                "response_type": "code",
                "scope": "openid profile email",
                "state": state,
                "nonce": nonce,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        if require_fresh:
            query += '&prompt=login&max_age=0'
        return LoginStart(
            f"{self.issuer}/protocol/openid-connect/auth?{query}", transaction_token
        )

    def complete_login(
        self, transaction_token: str, state: str, code: str
    ) -> LoginResult:
        verified = self.verify_login(transaction_token, state, code)
        principal = replace(verified.principal, audit_session_id=str(uuid4()))
        session_token, csrf_token = self.repository.create_session(principal, verified.refresh_token, verified.authorization_expires_at)
        return LoginResult(principal, session_token, csrf_token, verified.return_to, verified.fresh_authentication)

    def verify_login(self, transaction_token: str, state: str, code: str) -> VerifiedLogin:
        """Consume and validate login without creating an administrator session."""
        transaction = self.repository.consume_login(transaction_token, state)
        token_payload = self._post_form(
            f"{self.internal_realm_url}/protocol/openid-connect/token",
            {
                "grant_type": "authorization_code",
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "redirect_uri": self.callback_uri,
                "code": code,
                "code_verifier": transaction.pkce_verifier,
            },
        )
        id_token = str(token_payload.get("id_token") or "")
        if not id_token:
            raise OidcAuthError("Keycloak did not return an ID token.")
        claims = self._verify_id_token(id_token, transaction.nonce)
        auth_time = claims.get('auth_time')
        fresh = (type(auth_time) is int and transaction.started_at > 0
                 and transaction.started_at - 5 <= auth_time <= time.time() + 5)
        if transaction.require_fresh:
            authenticated_at = claims.get('auth_time')
            if (type(authenticated_at) is not int or transaction.started_at <= 0
                    or authenticated_at < transaction.started_at - 5
                    or authenticated_at > time.time() + 5):
                raise OidcAuthError('A fresh sign-in is required for this authorization exchange.')
        if self.client_id == CONSOLE_CLIENT_ID:
            access_claims = self._verify_access_token(str(token_payload.get('access_token') or ''))
            if access_claims['sub'] != claims['sub']:
                raise OidcAuthError('Access and identity tokens refer to different accounts.')
            claims = access_claims
        realm_access = claims.get("realm_access") or {}
        roles = frozenset(str(role) for role in realm_access.get("roles", []))
        if transaction.required_role and transaction.required_role not in roles:
            raise OidcAuthError('This account is not authorized for the requested connection.')
        principal = Principal(
            subject=str(claims["sub"]),
            username=str(claims.get("preferred_username") or claims["sub"]),
            email=str(claims["email"]) if claims.get("email") else None,
            roles=roles,
            issuer=self.issuer,
        )
        refresh_token = str(token_payload.get('refresh_token') or '')
        if self.client_id == CONSOLE_CLIENT_ID and not refresh_token:
            raise OidcAuthError('Keycloak did not return session refresh credentials.')
        return VerifiedLogin(principal, transaction.return_to, refresh_token,
                             min(float(claims['exp']), time.time() + AUTHORIZATION_MAX_AGE), fresh)

    def authenticate(self, session_token: str) -> Principal | None:
        return self.repository.get_principal(session_token, self._refresh)

    def csrf_is_valid(self, session_token: str, csrf_token: str) -> bool:
        return self.repository.csrf_is_valid(session_token, csrf_token)

    def logout(self, session_token: str) -> str:
        self.repository.delete_session(session_token)
        query = urlencode(
            {
                "client_id": self.client_id,
                "post_logout_redirect_uri": f"{self.console_public_url}/",
            }
        )
        return f"{self.issuer}/protocol/openid-connect/logout?{query}"

    def _verify_access_token(self, encoded: str) -> dict[str, Any]:
        try:
            header = jwt.get_unverified_header(encoded)
            if header.get('alg') not in ALLOWED_SIGNING_ALGORITHMS:
                raise OidcAuthError('Unsupported access-token algorithm.')
            jwks = self._get_json(f'{self.internal_realm_url}/protocol/openid-connect/certs')
            key = next((key for key in jwks.get('keys', []) if key.get('kid') == header.get('kid')), None)
            if key is None:
                raise OidcAuthError('Access-token signing key is unavailable.')
            claims = jwt.decode(encoded, jwt.PyJWK.from_dict(key).key, algorithms=ALLOWED_SIGNING_ALGORITHMS,
                                audience=API_AUDIENCE, issuer=self.issuer,
                                options={'require': ['exp', 'iat', 'iss', 'sub', 'aud']})
            if claims.get('typ') != 'Bearer' or claims.get('azp') != CONSOLE_CLIENT_ID:
                raise OidcAuthError('This token is not an application access token.')
            if claims['exp'] - claims['iat'] > AUTHORIZATION_MAX_AGE:
                raise OidcAuthError('Application access-token lifetime exceeds policy. Rerun setup.')
            return claims
        except (jwt.PyJWTError, ValueError, KeyError, TypeError) as error:
            raise OidcAuthError('The application access token could not be verified.') from error

    def _refresh(self, refresh_token: str):
        payload = self._post_form(f'{self.internal_realm_url}/protocol/openid-connect/token',
                                 {'grant_type': 'refresh_token', 'refresh_token': refresh_token,
                                  'client_id': self.client_id, 'client_secret': self.client_secret})
        claims = self._verify_access_token(str(payload.get('access_token') or ''))
        credentials = str(payload.get('refresh_token') or '')
        if not credentials:
            raise OidcAuthError('Keycloak did not return session refresh credentials.')
        principal = Principal(str(claims['sub']), str(claims.get('preferred_username') or claims['sub']),
                              claims.get('email'), frozenset((claims.get('realm_access') or {}).get('roles', [])), self.issuer)
        return principal, credentials, min(float(claims['exp']), time.time() + AUTHORIZATION_MAX_AGE)

    def _verify_id_token(self, encoded: str, expected_nonce: str) -> dict[str, Any]:
        try:
            header = jwt.get_unverified_header(encoded)
            if header.get("alg") not in ALLOWED_SIGNING_ALGORITHMS:
                raise OidcAuthError("Keycloak used an unsupported ID-token algorithm.")
            jwks = self._get_json(f"{self.internal_realm_url}/protocol/openid-connect/certs")
            key_data = next(
                (key for key in jwks.get("keys", []) if key.get("kid") == header.get("kid")),
                None,
            )
            if key_data is None:
                raise OidcAuthError("The Keycloak ID-token signing key is unavailable.")
            signing_key = jwt.PyJWK.from_dict(key_data).key
            claims = jwt.decode(
                encoded,
                signing_key,
                algorithms=ALLOWED_SIGNING_ALGORITHMS,
                audience=self.client_id,
                issuer=self.issuer,
                options={"require": ["exp", "iat", "iss", "sub", "aud", "nonce"]},
            )
        except OidcAuthError:
            raise
        except (jwt.PyJWTError, ValueError, KeyError) as error:
            raise OidcAuthError("The Keycloak ID token could not be verified.") from error
        if not hmac.compare_digest(str(claims.get("nonce") or ""), expected_nonce):
            raise OidcAuthError("The Keycloak ID-token nonce does not match this login.")
        return claims

    def _post_form(self, url: str, values: dict[str, str]) -> dict[str, Any]:
        request = Request(
            url,
            data=urlencode(values).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
            method="POST",
        )
        return self._open_json(request, "Keycloak rejected the Console sign-in response.")

    def _get_json(self, url: str) -> dict[str, Any]:
        return self._open_json(
            Request(url, headers={"Accept": "application/json"}),
            "Unable to read Keycloak signing keys.",
        )

    def _open_json(self, request: Request, message: str) -> dict[str, Any]:
        from shared.identity_routing import proxy_headers
        for name, value in proxy_headers(self.keycloak_public_url).items():
            request.add_header(name, value)
        try:
            with self.opener(request, timeout=10) as response:
                payload = json.loads(response.read())
        except HTTPError as error:
            if error.code >= 500:
                raise OidcUnavailableError(message) from error
            raise OidcAuthError(message) from error
        except (URLError, TimeoutError, OSError, json.JSONDecodeError) as error:
            raise OidcUnavailableError(message) from error
        if not isinstance(payload, dict):
            raise OidcAuthError(message)
        return payload
