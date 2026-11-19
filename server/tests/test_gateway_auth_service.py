# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import unittest
from email.message import Message
from unittest.mock import MagicMock, patch

from app.services.gateway_auth_service import GatewayAuthService


class _Response:
    status = 202

    def __init__(self) -> None:
        self.headers = Message()
        self.headers["X-Auth-Request-User"] = "operator"

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *_args: object) -> None:
        return None


class GatewayAuthServiceTests(unittest.TestCase):
    def service(self, *, environment: str = "development", opener=MagicMock()) -> GatewayAuthService:
        return GatewayAuthService(
            "postgresql://test",
            environment=environment,
            shared_verifier_url="http://oauth2-proxy/oauth2/auth",
            administrator_verifier_url="http://signoz-authz/oauth2/auth",
            opener=opener,
            cache_seconds=0,
        )

    def test_development_uses_oidc_verifier(self) -> None:
        """
        GIVEN the gateway auth service case configured with opener and connection.
        WHEN self.service(opener=opener).authorize() runs.
        THEN development uses OIDC verifier.
        """
        opener = MagicMock(return_value=_Response())
        connection = MagicMock()
        cursor = MagicMock()
        connection.__enter__.return_value = connection
        connection.cursor.return_value.__enter__.return_value = cursor
        cursor.fetchone.return_value = (True,)

        result = self.service(opener=opener).authorize("administrator", {})

        self.assertEqual(result.status_code, 202)
        opener.assert_called_once()

    def test_production_never_bypasses_the_oidc_verifier(self) -> None:
        """
        GIVEN the gateway auth service case configured with opener.
        WHEN authorize() runs.
        THEN request.full_url equals 'http://oauth2-proxy/oauth2/auth' and
          request.get_header() equals 'session=value'.
        """
        opener = MagicMock(return_value=_Response())
        result = self.service(environment="production", opener=opener).authorize(
            "shared", {"cookie": "session=value", "x-forwarded-uri": "/"}
        )

        request = opener.call_args.args[0]
        self.assertEqual(request.full_url, "http://oauth2-proxy/oauth2/auth")
        self.assertEqual(request.get_header("Cookie"), "session=value")
        self.assertEqual(result.status_code, 202)
        self.assertNotIn("x-auth-request-user", result.headers)

    def test_unknown_policy_is_denied_even_in_no_auth_mode(self) -> None:
        """
        GIVEN the gateway auth service fixtures used by this case.
        WHEN self.service().authorize() runs.
        THEN unknown policy is denied even in no auth mode.
        """
        result = self.service().authorize("unknown", {})

        self.assertEqual(result.status_code, 403)


if __name__ == "__main__":
    unittest.main()
