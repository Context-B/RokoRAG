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

    def links(self, *, no_auth: bool = False, identity_administrator: bool = False, pipeline_administrator: bool = False) -> tuple[ServiceLink, ...]:
        keycloak = from_environment("KEYCLOAK_PUBLIC_URL")
        links = (
            ServiceLink(
                key="backups",
                name="Backups",
                description="Configure encrypted backup exports, schedules, and restores.",
                url="/services/backups",
                authentication="Pipeline administration permission",
                authentication_ready=True,
            ),
            ServiceLink(
                key="signoz",
                name="SigNoz",
                description="Search operational logs and service telemetry.",
                url=("/services/signoz" if os.environ.get("ROKORAG_OBSERVABILITY_ENABLED", "true").lower() == "false"
                     else from_environment("SIGNOZ_PUBLIC_URL")),
                authentication="Development no-auth; native SigNoz login" if no_auth else "Shared sign-in; read-only logs and telemetry",
                authentication_ready=True,
            ),
            ServiceLink(
                key="bifrost",
                name="BiFrost models",
                description="Administer cloud model deployments and providers.",
                url="/admin/ai?tab=models",
                authentication="RokoRAG Console session",
                authentication_ready=True,
            ),
            ServiceLink(
                key="keycloak",
                name="Identity management",
                description="Manage RokoRAG users, groups, roles, and identity providers.",
                url=child_url(keycloak, IDENTITY_ADMIN_PATH) + "#/rokorag/users",
                authentication="Shared sign-in; Identity administration role required",
                authentication_ready=True,
            ),
            ServiceLink(
                key="keycloak-advanced",
                name="Advanced Identity Settings",
                description="Manage installation-wide identity configuration.",
                url=child_url(keycloak, IDENTITY_ADMIN_PATH) + "#/master",
                authentication="Shared sign-in; Identity administration role required",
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
        return tuple(link for link in links
                     if (link.key not in {'keycloak', 'keycloak-advanced'} or identity_administrator)
                     and (link.key not in {'backups', 'bifrost'} or pipeline_administrator))
