# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from jinja2 import Environment, FileSystemLoader, select_autoescape

from console.services.identity_bootstrap_service import (
    EnterpriseOidcInput,
    IdentityBootstrapError,
    IdentityBootstrapService,
    IdentityBootstrapState,
    KeycloakAdminClient,
    LocalIdentityInput,
)


class _Repository:
    def __init__(self) -> None:
        self.state = IdentityBootstrapState()
        self.saved: list[dict[str, object]] = []

    def get(self) -> IdentityBootstrapState:
        return self.state

    def grant_initial_identity_administrator(self, keycloak, subject):
        self.state = replace(self.state, initial_identity_subject=subject,
                             identity_admin_granted_at=datetime.now(timezone.utc))

    def record_selected_administrator(self, subject):
        self.state = replace(self.state, initial_identity_subject=subject)

    def record_verified_login(self, subject):
        self.verified_logins = getattr(self, 'verified_logins', []) + [subject]

    def complete_after_verified_administrator(self) -> IdentityBootstrapState:
        if self.state.status not in {"awaiting_login_verification", "complete"}:
            raise IdentityBootstrapError(
                "Identity setup is not waiting for administrator verification."
            )
        # The real repository updates status only and preserves the recorded subject.
        self.state = replace(self.state, status="complete")
        return self.state

    def save(self, **values: object) -> IdentityBootstrapState:
        self.saved.append(values)
        self.state = IdentityBootstrapState(
            status=str(values["status"]),
            identity_mode=str(values["identity_mode"]),
            issuer_url=str(values["issuer_url"]) if values.get("issuer_url") else None,
            provider_alias=str(values["provider_alias"]) if values.get("provider_alias") else None,
            administrator_claim=(
                str(values["administrator_claim"])
                if values.get("administrator_claim")
                else None
            ),
            administrator_claim_value=(
                str(values["administrator_claim_value"])
                if values.get("administrator_claim_value")
                else None
            ),
            last_error=str(values["last_error"]) if values.get("last_error") else None,
            initial_identity_subject=self.state.initial_identity_subject,
            identity_admin_granted_at=self.state.identity_admin_granted_at,
            identity_admin_auto_assign=True,
        )
        return self.state


class _Keycloak:
    def __init__(self, failure: str | None = None) -> None:
        self.failure = failure
        self.base_calls: list[tuple[str, str]] = []
        self.local_calls: list[LocalIdentityInput] = []
        self.enterprise_calls: list[EnterpriseOidcInput] = []

    def provision_base_realm(
        self,
        public_url: str,
        client_secret: str,
        _gateway_public_url: str = "",
        _gateway_client_secret: str = "",
        _litellm_public_url: str = "",
        _litellm_client_secret: str = "",
    ) -> None:
        self.base_calls.append((public_url, client_secret))
        if self.failure:
            raise IdentityBootstrapError(self.failure)

    def provision_local_administrator(self, values: LocalIdentityInput) -> str:
        self.local_calls.append(values)
        return 'initial-user-id'

    def provision_enterprise_oidc(self, values: EnterpriseOidcInput) -> str:
        self.enterprise_calls.append(values)
        return values.issuer_url


class IdentityBootstrapServiceTests(unittest.TestCase):
    def test_unconfigured_console_has_no_browser_account_creation(self):
        """
        GIVEN the identity bootstrap service fixtures used by this case.
        WHEN self.render_setup() runs.
        THEN unconfigured console has no browser account creation.
        """
        html = self.render_setup()
        self.assertIn('Finish server setup', html)
        self.assertNotIn('<form', html)
        self.assertNotIn('setup_key', html)
        self.assertIn('federation is not required', html)

    def test_provisioned_console_offers_sign_in(self):
        """
        GIVEN the identity bootstrap service fixtures used by this case.
        WHEN self.render_setup() runs.
        THEN 'href="/auth/login"' appears in html and 'Sign in' appears in html.
        """
        html = self.render_setup(state=IdentityBootstrapState(
            status='awaiting_login_verification', identity_mode='local'))
        self.assertIn('href="/auth/login"', html)
        self.assertIn('Sign in', html)
        self.assertNotIn('setup_key', html)

    @staticmethod
    def render_setup(
        selected_mode: str = "", state: IdentityBootstrapState | None = None
    ) -> str:
        template_root = Path(__file__).parents[1] / "console" / "templates"
        environment = Environment(
            loader=FileSystemLoader(template_root),
            autoescape=select_autoescape(["html"]),
        )
        return environment.get_template("setup/identity.html").render(
            state=state or IdentityBootstrapState(),
            error="",
            selected_mode=selected_mode,
            unlocked=True,
            claim_active=False,
            development=True,
        )

    def service(
        self,
        *,
        environment: str = "development",
        failure: str | None = None,
    ) -> tuple[IdentityBootstrapService, _Repository, _Keycloak]:
        repository = _Repository()
        keycloak = _Keycloak(failure)
        service = IdentityBootstrapService(
            repository,  # type: ignore[arg-type]
            keycloak,  # type: ignore[arg-type]
            environment=environment,
            console_public_url="http://localhost:18010",
            console_client_secret="console-secret",
        )
        return service, repository, keycloak

    def test_local_setup_provisions_temporary_admin_and_awaits_login(self) -> None:
        """
        GIVEN the identity bootstrap service fixtures used by this case.
        WHEN service.configure_local() runs.
        THEN state.status equals 'awaiting_login_verification' and state.identity_mode
          equals 'local'.
        """
        service, repository, keycloak = self.service()

        state = service.configure_local(
            LocalIdentityInput("local.admin", "admin@example.test", "temporary-password")
        )

        self.assertEqual(state.status, "awaiting_login_verification")
        self.assertEqual(state.identity_mode, "local")
        self.assertEqual(keycloak.base_calls, [("http://localhost:18010", "console-secret")])
        self.assertEqual(keycloak.local_calls[0].username, "local.admin")
        self.assertNotIn("temporary-password", repr(repository.saved))

    def test_enterprise_secret_trims_pasted_whitespace(self):
        """
        GIVEN the identity bootstrap service case configured with values.
        WHEN service._validate_enterprise() runs.
        THEN service._validate_enterprise(values).client_secret equals 'secret'.
        """
        service, _, _ = self.service()
        values = EnterpriseOidcInput(
            issuer_url='https://id.example.test', client_id='client', client_secret=' \tsecret\r\n',
            administrator_claim='groups', administrator_claim_value='admins')
        self.assertEqual(service._validate_enterprise(values).client_secret, 'secret')

    def test_verified_administrator_completes_the_bootstrap_boundary(self) -> None:
        """
        GIVEN the identity bootstrap service fixtures used by this case.
        WHEN service.complete_after_verified_administrator() runs.
        THEN state.status equals 'complete' and state.identity_mode equals 'local'.
        """
        service, repository, _ = self.service()
        repository.state = IdentityBootstrapState(
            status="awaiting_login_verification", identity_mode="local"
        )

        state = service.complete_after_verified_administrator('initial-user-id')

        self.assertEqual(state.status, "complete")
        self.assertEqual(state.identity_mode, "local")
        # Console records the selection only; the privileged grant happens on the host.
        self.assertEqual(state.initial_identity_subject, 'initial-user-id')
        self.assertIsNone(state.identity_admin_granted_at)

    def test_enterprise_setup_records_only_non_secret_mapping_metadata(self) -> None:
        """
        GIVEN the identity bootstrap service fixtures used by this case.
        WHEN service.configure_enterprise() runs.
        THEN enterprise setup records only non secret mapping metadata.
        """
        service, repository, keycloak = self.service()

        state = service.configure_enterprise(
            EnterpriseOidcInput(
                issuer_url="https://identity.example.test/",
                client_id="rokorag",
                client_secret="upstream-secret",
                administrator_claim="groups",
                administrator_claim_value="RokoRAG-Admins",
            )
        )

        self.assertEqual(state.status, "awaiting_login_verification")
        self.assertEqual(state.issuer_url, "https://identity.example.test")
        self.assertEqual(state.administrator_claim_value, "RokoRAG-Admins")
        self.assertEqual(keycloak.enterprise_calls[0].client_secret, "upstream-secret")
        self.assertNotIn("upstream-secret", repr(repository.saved))

    def test_no_auth_is_rejected_outside_development(self) -> None:
        """
        GIVEN the identity bootstrap service fixtures used by this case.
        WHEN service.configure_no_auth() runs.
        THEN no auth is rejected outside development.
        """
        service, repository, _ = self.service(environment="production")

        with self.assertRaisesRegex(IdentityBootstrapError, "Sign-in is required"):
            service.configure_no_auth()

        self.assertEqual(repository.state.status, "pending")

    def test_no_auth_is_rejected_in_development(self) -> None:
        """
        GIVEN the identity bootstrap service fixtures used by this case.
        WHEN service.configure_no_auth() runs.
        THEN no auth is rejected in development.
        """
        service, _, _ = self.service()

        with self.assertRaisesRegex(IdentityBootstrapError, 'Sign-in is required'):
            service.configure_no_auth()

    def test_provisioning_failure_is_retryable_and_sanitized(self) -> None:
        """
        GIVEN the identity bootstrap service fixtures used by this case.
        WHEN self.service() runs.
        THEN provisioning failure is retryable and sanitized.
        """
        service, repository, _ = self.service(failure="Keycloak unavailable")

        with self.assertRaisesRegex(IdentityBootstrapError, "Keycloak unavailable"):
            service.configure_local(
                LocalIdentityInput("local.admin", "admin@example.test", "temporary-password")
            )

        self.assertEqual(repository.state.status, "failed")
        self.assertEqual(repository.state.last_error, "Keycloak unavailable")

    def test_local_password_policy_is_checked_before_state_changes(self) -> None:
        """
        GIVEN the identity bootstrap service fixtures used by this case.
        WHEN service.configure_local() runs.
        THEN local password policy is checked before state changes.
        """
        service, repository, _ = self.service()

        with self.assertRaisesRegex(IdentityBootstrapError, "at least 14"):
            service.configure_local(LocalIdentityInput("admin", "admin@example.test", "short"))

        self.assertEqual(repository.saved, [])

    def test_production_enterprise_issuer_requires_https(self) -> None:
        """
        GIVEN the identity bootstrap service fixtures used by this case.
        WHEN service.configure_enterprise() runs.
        THEN production enterprise issuer requires HTTPS.
        """
        service, repository, _ = self.service(environment="production")

        with self.assertRaisesRegex(IdentityBootstrapError, "must use HTTPS"):
            service.configure_enterprise(
                EnterpriseOidcInput(
                    issuer_url="http://identity.example.test",
                    client_id="rokorag",
                    client_secret="secret",
                    administrator_claim="groups",
                    administrator_claim_value="admins",
                )
            )

        self.assertEqual(repository.saved, [])

    def test_completed_setup_cannot_be_reconfigured(self) -> None:
        """
        GIVEN the identity bootstrap service fixtures used by this case.
        WHEN self.service() runs.
        THEN completed setup cannot be reconfigured.
        """
        service, repository, _ = self.service()
        repository.state = IdentityBootstrapState(status="complete", identity_mode="no_auth")

        with self.assertRaisesRegex(IdentityBootstrapError, "Sign-in is required"):
            service.configure_no_auth()

    def test_console_client_maps_realm_roles_into_the_verified_id_token(self) -> None:
        """
        GIVEN the identity bootstrap service case configured with client.
        WHEN client._ensure_console_client() runs.
        THEN mapper_call.args[0] equals 'POST' and '/protocol-mappers/models' appears in
          mapper_call.args[1].
        """
        client = KeycloakAdminClient("http://keycloak:8080", "admin", "password")
        client._request = Mock(  # type: ignore[method-assign]
            side_effect=[
                (200, [{"id": "console-client-id"}]),
                (204, None),
                (200, []),
                (201, None),
                (200, []),
                (201, None),
            ]
        )

        client._ensure_console_client("https://console.example.test", "secret")

        mapper_call = client._request.call_args_list[3]
        self.assertEqual(mapper_call.args[0], "POST")
        self.assertIn("/protocol-mappers/models", mapper_call.args[1])
        self.assertEqual(
            mapper_call.args[2]["config"]["claim.name"], "realm_access.roles"
        )
        self.assertEqual(mapper_call.args[2]["config"]["id.token.claim"], "true")

    def test_existing_console_role_mapper_preserves_its_id_on_update(self) -> None:
        """
        GIVEN the identity bootstrap service case configured with client.
        WHEN client._ensure_console_role_mapper() runs.
        THEN existing console role mapper preserves its ID on update.
        """
        client = KeycloakAdminClient("http://keycloak:8080", "admin", "password")
        client._request = Mock(  # type: ignore[method-assign]
            side_effect=[
                (200, [{"id": "existing-mapper", "name": "RokoRAG realm roles in ID token"}]),
                (204, None),
            ]
        )

        client._ensure_console_role_mapper("console-client-id")

        update = client._request.call_args_list[-1]
        self.assertEqual(update.args[0], "PUT")
        self.assertEqual(update.args[2]["id"], "existing-mapper")

    def test_gateway_client_has_explicit_role_and_audience_mappers(self) -> None:
        """
        GIVEN the identity bootstrap service case configured with client.
        WHEN client._ensure_gateway_client() runs.
        THEN gateway client has explicit role and audience mappers.
        """
        client = KeycloakAdminClient("http://keycloak:8080", "admin", "password")
        client._request = Mock(  # type: ignore[method-assign]
            side_effect=[
                (200, [{"id": "gateway-client-id"}]),
                (204, None),
                (200, []),
                (201, None),
                (201, None),
            ]
        )

        client._ensure_gateway_client("https://apps.example.test", "secret")

        mapper_calls = client._request.call_args_list[-2:]
        role_mapper = mapper_calls[0].args[2]
        audience_mapper = mapper_calls[1].args[2]
        self.assertEqual(role_mapper["config"]["claim.name"], "realm_access.roles")
        self.assertEqual(role_mapper["config"]["id.token.claim"], "true")
        self.assertEqual(
            audience_mapper["config"]["included.client.audience"],
            "rokorag-gateway",
        )

    def test_litellm_client_uses_its_native_sso_callback(self) -> None:
        """
        GIVEN the identity bootstrap service case configured with client.
        WHEN client._ensure_litellm_client() runs.
        THEN LiteLLM client uses its native sso callback.
        """
        client = KeycloakAdminClient("http://keycloak:8080", "admin", "password")
        client._request = Mock(  # type: ignore[method-assign]
            side_effect=[
                (200, []),
                (201, None),
                (200, [{"id": "litellm-client-id"}]),
                (200, []),
                (201, None),
            ]
        )

        client._ensure_litellm_client("https://models.example.test/", "secret")

        create = client._request.call_args_list[1]
        representation = create.args[2]
        self.assertEqual(representation["clientId"], "rokorag-litellm")
        self.assertEqual(
            representation["redirectUris"],
            ["https://models.example.test/sso/callback"],
        )
        self.assertEqual(representation["webOrigins"], ["https://models.example.test"])
        self.assertEqual(
            representation["attributes"]["pkce.code.challenge.method"], "S256"
        )

        mapper = client._request.call_args_list[-1].args[2]
        self.assertEqual(mapper["config"]["claim.name"], "realm_access.roles")
        self.assertEqual(mapper["config"]["userinfo.token.claim"], "true")

    def test_existing_litellm_role_mapper_preserves_its_id_on_update(self) -> None:
        """
        GIVEN the identity bootstrap service case configured with client.
        WHEN client._ensure_litellm_role_mapper() runs.
        THEN existing LiteLLM role mapper preserves its ID on update.
        """
        client = KeycloakAdminClient("http://keycloak:8080", "admin", "password")
        client._request = Mock(  # type: ignore[method-assign]
            side_effect=[
                (
                    200,
                    [
                        {
                            "id": "existing-mapper",
                            "name": "RokoRAG LiteLLM realm roles",
                        }
                    ],
                ),
                (204, None),
            ]
        )

        client._ensure_litellm_role_mapper("litellm-client-id")

        update = client._request.call_args_list[-1]
        self.assertEqual(update.args[0], "PUT")
        self.assertEqual(update.args[2]["id"], "existing-mapper")
        self.assertEqual(update.args[2]["config"]["userinfo.token.claim"], "true")


if __name__ == "__main__":
    unittest.main()
