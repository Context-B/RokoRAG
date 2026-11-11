# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import os
from dataclasses import dataclass
from shared.public_urls import from_environment, child_url, IDENTITY_ADMIN_PATH


@dataclass(frozen=True, slots=True)
class ServiceLink:
    key: str
    name: str
    description: str
    url: str
    authentication: str
    authentication_ready: bool


class NavigationService:
    @classmethod
    def from_environment(cls) -> NavigationService:
        return cls()

    def links(self, *, no_auth: bool = False) -> tuple[ServiceLink, ...]:
        keycloak = from_environment("KEYCLOAK_PUBLIC_URL")
        return (
            ServiceLink(
                key="backups",
                name="Backups",
                description="Configure database backups, storage, schedules, and restores in Databasus.",
                url="/services/backups",
                authentication="RokoRAG administrator session and Databasus sign-in",
                authentication_ready=True,
            ),
            ServiceLink(
                key="signoz",
                name="SigNoz",
                description="Search operational logs and service telemetry.",
                url=("/services/signoz" if os.environ.get("ROKORAG_OBSERVABILITY_ENABLED", "true").lower() == "false"
                     else from_environment("SIGNOZ_PUBLIC_URL")),
                authentication="Development no-auth; native SigNoz login" if no_auth else "Administrator-only shared Keycloak SSO",
                authentication_ready=True,
            ),
            ServiceLink(
                key="litellm",
                name="Bifrost models",
                description="Administer cloud model deployments and providers.",
                url="/admin/ai?tab=models",
                authentication="RokoRAG Console session",
                authentication_ready=True,
            ),
            ServiceLink(
                key="keycloak",
                name="Keycloak",
                description="Manage identity providers, users, roles, and sessions.",
                url=child_url(keycloak, IDENTITY_ADMIN_PATH),
                authentication="Native Keycloak authentication",
                authentication_ready=True,
            ),
            ServiceLink(
                key="traefik",
                name="Traefik",
                description="Inspect edge routers, middleware, and upstream services.",
                url=from_environment("TRAEFIK_DASHBOARD_PUBLIC_URL"),
                authentication="Development no-auth" if no_auth else "Shared Keycloak SSO",
                authentication_ready=True,
            ),
        )
