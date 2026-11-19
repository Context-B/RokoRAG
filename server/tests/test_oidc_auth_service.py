# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import json
import time
import unittest
from urllib.parse import parse_qs, urlparse

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from console.services.oidc_auth_service import (
    LoginTransaction,
    OidcAuthError,
    OidcAuthService,
    Principal,
)


class _Repository:
    def __init__(self) -> None:
        self.login: tuple[str, str, str, str, str] | None = None
        self.session_principal: Principal | None = None
        self.require_fresh = False
        self.required_role = None
        self.started_at = int(time.time())

    def create_login(
        self,
        transaction_token: str,
        state: str,
        nonce: str,
        pkce_verifier: str,
        return_to: str,
        *, require_fresh: bool = False, required_role: str | None = None,
    ) -> None:
        self.login = (transaction_token, state, nonce, pkce_verifier, return_to)
        self.require_fresh, self.required_role = require_fresh, required_role

    def consume_login(self, transaction_token: str, state: str) -> LoginTransaction:
        assert self.login is not None
        self.assert_equal((transaction_token, state), self.login[:2])
        transaction = LoginTransaction(self.login[2], self.login[3], self.login[4],
                                       self.require_fresh, self.required_role, self.started_at)
        self.login = None
        return transaction

    @staticmethod
    def assert_equal(left: object, right: object) -> None:
        if left != right:
            raise AssertionError(f"{left!r} != {right!r}")

    def create_session(self, principal: Principal, refresh_token, authorization_expires_at) -> tuple[str, str]:
        self.session_principal = principal
        return "opaque-session", "csrf-token"

    def get_principal(self, _session_token: str, refresh) -> Principal | None:
        return self.session_principal

    def csrf_is_valid(self, _session_token: str, csrf_token: str) -> bool:
        return csrf_token == "csrf-token"

    def delete_session(self, _session_token: str) -> None:
        self.session_principal = None


class _Response:
    def __init__(self, value: dict[str, object]) -> None:
        self.value = value

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def read(self) -> bytes:
        return json.dumps(self.value).encode()


class OidcAuthServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repository = _Repository()
        self.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.private_key.public_key()))
        jwk.update({"kid": "test-key", "use": "sig", "alg": "RS256"})
        self.jwks = {"keys": [jwk]}
        self.id_token = ""
        self.service = OidcAuthService(
            self.repository,  # type: ignore[arg-type]
            keycloak_internal_url="http://keycloak:8080",
            keycloak_public_url="http://localhost:18050",
            console_public_url="http://localhost:18010",
            client_secret="client-secret",
            opener=self.open,
        )

    def open(self, request: object, timeout: int) -> _Response:
        self.assertEqual(timeout, 10)
        self.assertEqual(request.get_header('X-forwarded-host'), 'localhost:18050')
        self.assertEqual(request.get_header('X-forwarded-proto'), 'http')
        self.assertEqual(request.get_header('X-forwarded-port'), '18050')
        url = request.full_url  # type: ignore[attr-defined]
        if url.endswith("/certs"):
            return _Response(self.jwks)
        if url.endswith("/token"):
            claims = jwt.decode(self.id_token, options={'verify_signature': False})
            claims.update(aud='rokorag-api', typ='Bearer', azp='rokorag-console', exp=claims['iat'] + 60)
            access = jwt.encode(claims, self.private_key, algorithm='RS256', headers={'kid': 'test-key'})
            return _Response({'id_token': self.id_token, 'access_token': access, 'refresh_token': 'server-only'})
        raise AssertionError(f"Unexpected URL: {url}")

    def signed_token(self, nonce: str, *, algorithm: str = "RS256", auth_time=None) -> str:
        now = int(time.time())
        return jwt.encode(
            {
                "iss": "http://localhost:18050/realms/rokorag",
                "aud": "rokorag-console",
                "sub": "administrator-id",
                "preferred_username": "local.admin",
                "email": "admin@example.test",
                "nonce": nonce,
                "iat": now,
                "exp": now + 300,
                "realm_access": {"roles": ["rokorag-pipeline-admin"]},
                **({'auth_time': auth_time} if auth_time is not None else {}),
            },
            self.private_key,
            algorithm=algorithm,
            headers={"kid": "test-key"},
        )

    def test_login_uses_authorization_code_pkce_state_and_nonce(self) -> None:
        """
        GIVEN the OIDC auth service fixtures used by this case.
        WHEN self.service.begin_login() runs.
        THEN login uses authorization code pkce state and nonce.
        """
        start = self.service.begin_login("//attacker.example")

        self.assertIsNotNone(self.repository.login)
        assert self.repository.login is not None
        self.assertEqual(self.repository.login[4], "/")
        query = parse_qs(urlparse(start.authorization_url).query)
        self.assertEqual(query["response_type"], ["code"])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertEqual(query["state"], [self.repository.login[1]])
        self.assertEqual(query["nonce"], [self.repository.login[2]])
        self.assertNotEqual(query["code_challenge"][0], self.repository.login[3])

    def test_verified_administrator_creates_opaque_console_session(self) -> None:
        """
        GIVEN the OIDC auth service fixtures used by this case.
        WHEN self.service.begin_login() runs.
        THEN self.repository.login is not None and
          result.principal.is_pipeline_administrator is true.
        """
        start = self.service.begin_login("/admin/ai")
        assert self.repository.login is not None
        self.id_token = self.signed_token(self.repository.login[2])

        result = self.service.complete_login(
            start.transaction_token, self.repository.login[1], "authorization-code"
        )

        self.assertTrue(result.principal.is_pipeline_administrator)
        self.assertEqual(result.principal.username, "local.admin")
        self.assertEqual(result.session_token, "opaque-session")
        self.assertEqual(result.return_to, "/admin/ai")

    def test_verified_identity_does_not_create_a_console_session(self):
        """
        GIVEN the OIDC auth service case configured with start.
        WHEN self.service.verify_login() runs.
        THEN verified identity does not create a console session.
        """
        start = self.service.begin_login('/d/document', required_role='rokorag-pipeline-admin')
        self.id_token = self.signed_token(self.repository.login[2])
        verified = self.service.verify_login(start.transaction_token, self.repository.login[1], 'code')
        self.assertEqual(verified.principal.subject, 'administrator-id')
        self.assertEqual(verified.return_to, '/d/document')
        self.assertIsNone(self.repository.session_principal)

    def test_personal_client_uses_its_own_callback_and_rejects_console_audience(self):
        """
        GIVEN the OIDC auth service case configured with start.
        WHEN parse_qs() runs.
        THEN personal client uses its own callback and rejects console audience.
        """
        service = OidcAuthService(self.repository,
            keycloak_internal_url='http://keycloak:8080',
            keycloak_public_url='http://localhost:18050',
            console_public_url='https://chat.example.test', client_secret='secret',
            client_id='rokorag-personal-claude', callback_path='/personal/callback', opener=self.open)
        start = service.begin_login()
        query = parse_qs(urlparse(start.authorization_url).query)
        self.assertEqual(query['client_id'], ['rokorag-personal-claude'])
        self.assertEqual(query['redirect_uri'], ['https://chat.example.test/personal/callback'])
        self.id_token = self.signed_token(self.repository.login[2])
        with self.assertRaises(OidcAuthError):
            service.verify_login(start.transaction_token, self.repository.login[1], 'code')
        self.assertIsNone(self.repository.session_principal)

    def test_callback_path_cannot_change_origin_or_include_parameters(self):
        """
        GIVEN the OIDC auth service fixtures used by this case.
        WHEN the test evaluates the prepared state.
        THEN callback path cannot change origin or include parameters.
        """
        for path in ('//evil.test/callback', '/\\evil.test', '/callback?next=x', '/callback#fragment'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                OidcAuthService(self.repository, keycloak_internal_url='http://keycloak:8080',
                    keycloak_public_url='https://id.example.test', console_public_url='https://console.example.test',
                    client_secret='secret', callback_path=path)

    def test_id_token_nonce_must_match_the_browser_login(self) -> None:
        """
        GIVEN the OIDC auth service fixtures used by this case.
        WHEN self.service.begin_login() runs.
        THEN ID token nonce must match the browser login.
        """
        start = self.service.begin_login()
        assert self.repository.login is not None
        self.id_token = self.signed_token("different-nonce")

        with self.assertRaisesRegex(OidcAuthError, "nonce does not match"):
            self.service.complete_login(
                start.transaction_token, self.repository.login[1], "authorization-code"
            )

    def test_valid_signature_from_another_connection_issuer_is_rejected(self):
        """
        GIVEN the OIDC auth service case configured with start and nonce.
        WHEN jwt.encode() runs.
        THEN valid signature from another connection issuer is rejected.
        """
        start = self.service.begin_login()
        nonce = self.repository.login[2]
        claims = jwt.decode(self.signed_token(nonce), options={'verify_signature': False})
        claims['iss'] = 'https://remote.example.test/identity/realms/rokorag'
        self.id_token = jwt.encode(claims, self.private_key, algorithm='RS256', headers={'kid': 'test-key'})
        with self.assertRaisesRegex(OidcAuthError, 'could not be verified'):
            self.service.complete_login(start.transaction_token, self.repository.login[1], 'code')
        self.assertIsNone(self.repository.session_principal)

    def test_fresh_login_requests_reauthentication_and_rejects_old_or_missing_auth_time(self):
        """
        GIVEN the OIDC auth service fixtures used by this case.
        WHEN self.service.begin_login() runs.
        THEN fresh login requests reauthentication and rejects old or missing auth time.
        """
        for auth_time in (None, int(time.time()) - 300, int(time.time()) + 300, 'today', True):
            with self.subTest(auth_time=auth_time):
                start = self.service.begin_login(require_fresh=True)
                query = parse_qs(urlparse(start.authorization_url).query)
                self.assertEqual(query['prompt'], ['login'])
                self.assertEqual(query['max_age'], ['0'])
                self.id_token = self.signed_token(self.repository.login[2], auth_time=auth_time)
                with self.assertRaisesRegex(OidcAuthError, 'fresh sign-in'):
                    self.service.complete_login(start.transaction_token, self.repository.login[1], 'code')
                self.assertIsNone(self.repository.session_principal)

    def test_fresh_login_checks_role_before_creating_session(self):
        """
        GIVEN the OIDC auth service fixtures used by this case.
        WHEN self.service.begin_login() runs.
        THEN self.repository.session_principal is absent.
        """
        start = self.service.begin_login(require_fresh=True, required_role='rokorag-owner')
        self.id_token = self.signed_token(self.repository.login[2], auth_time=int(time.time()))
        with self.assertRaisesRegex(OidcAuthError, 'not authorized'):
            self.service.complete_login(start.transaction_token, self.repository.login[1], 'code')
        self.assertIsNone(self.repository.session_principal)

    def test_fresh_login_accepts_recent_authentication(self):
        """
        GIVEN the OIDC auth service case configured with start.
        WHEN self.service.complete_login() runs.
        THEN fresh login accepts recent authentication.
        """
        start = self.service.begin_login(require_fresh=True, required_role='rokorag-pipeline-admin')
        self.id_token = self.signed_token(self.repository.login[2], auth_time=int(time.time()))
        result = self.service.complete_login(start.transaction_token, self.repository.login[1], 'code')
        self.assertTrue(result.principal.is_pipeline_administrator)
        self.assertIsNone(self.repository.login)

    def test_redirects_cannot_escape_to_another_host(self):
        """
        GIVEN the OIDC auth service fixtures used by this case.
        WHEN self.service.begin_login() runs.
        THEN redirects cannot escape to another host.
        """
        for value in ('//evil.test', '/\\evil.test', '/\nevil.test'):
            self.service.begin_login(value)
            self.assertEqual(self.repository.login[4], '/')


if __name__ == "__main__":
    unittest.main()
