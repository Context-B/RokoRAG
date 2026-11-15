# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.request import Request, HTTPRedirectHandler, build_opener


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def urlopen(request, timeout):
    return build_opener(_NoRedirect).open(request, timeout=timeout)


from app.core.config import settings


AUTH_RESPONSE_HEADERS = (
    "Location",
    "Cache-Control",
)
FORWARDED_REQUEST_HEADERS = (
    "origin",
    "cookie",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-method",
    "x-forwarded-proto",
    "x-forwarded-uri",
)


@dataclass(frozen=True, slots=True)
class GatewayAuthResult:
    status_code: int
    headers: dict[str, str]


class GatewayAuthService:
    """Select the gateway authentication policy established during setup."""

    def __init__(
        self,
        database_url: str,
        *,
        environment: str,
        shared_verifier_url: str,
        administrator_verifier_url: str,
        opener: Callable[..., object] = urlopen,
        cache_seconds: float = 5.0,
    ) -> None:
        self.database_url = database_url
        self.environment = environment.lower()
        self.verifier_urls = {
            "shared": shared_verifier_url,
            "administrator": administrator_verifier_url,
        }
        self.opener = opener
        self.cache_seconds = cache_seconds

    @classmethod
    def from_environment(cls) -> GatewayAuthService:
        return cls(
            settings.database_url,
            environment=settings.environment,
            shared_verifier_url=os.environ.get(
                "OAUTH2_PROXY_AUTH_URL", "http://console:8010/internal/tool-auth/shared"
            ),
            administrator_verifier_url=os.environ.get(
                "SIGNOZ_AUTH_PROXY_URL", "http://console:8010/internal/tool-auth/administrator"
            ),
        )

    def authorize(
        self, policy: str, request_headers: Mapping[str, str]
    ) -> GatewayAuthResult:
        verifier_url = self.verifier_urls.get(policy)
        if not verifier_url:
            return GatewayAuthResult(status_code=403, headers={})
        headers = {
            name: value
            for name in FORWARDED_REQUEST_HEADERS
            if (value := request_headers.get(name))
        }
        request = Request(verifier_url, headers=headers, method="GET")
        try:
            with self.opener(request, timeout=5.0) as response:
                return GatewayAuthResult(
                    status_code=int(response.status),
                    headers=self._auth_headers(response.headers),
                )
        except HTTPError as error:
            return GatewayAuthResult(
                status_code=error.code,
                headers=self._auth_headers(error.headers),
            )
        except (URLError, TimeoutError, OSError):
            # Authentication infrastructure failures must never open access.
            return GatewayAuthResult(status_code=503, headers={})

    @staticmethod
    def _auth_headers(headers: Mapping[str, str]) -> dict[str, str]:
        return {
            name: value
            for name in AUTH_RESPONSE_HEADERS
            if (value := headers.get(name))
        }
