# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Delegate verification to Native through the paired RokoRAG backend."""
import logging

import httpx
from mcp.server.auth.provider import AccessToken
from mcp_service.errors import BackendFailure


logger = logging.getLogger(__name__)


class TokenVerificationUnavailable(BackendFailure):
    """The authentication dependency could not determine token validity."""

    def __init__(self, message: str, status_code: int | None = None, retry=None):
        suffix = f' (HTTP {status_code})' if status_code is not None else ''
        super().__init__(message + suffix, status_code or 503, retry)


class NativeTokenVerifier:
    def __init__(self, settings):
        self.settings = settings

    async def verify_token(self, token: str):
        if not token or len(token) > 16384 or any(c.isspace() for c in token):
            return None
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.post(self.settings.backend_url + '/api/v1/search/authenticate',
                                             headers={'Authorization': 'Bearer ' + token, 'X-RokoRAG-Chat-Provider': self.settings.provider})
            if response.status_code == 401:
                return None
            if response.status_code != 200:
                raise TokenVerificationUnavailable(
                    'RokoRAG authentication failed', response.status_code, response.headers.get('retry-after')
                )
            result = response.json()
            if result == {'active': False}:
                return None
            if not isinstance(result, dict) or result.get('active') is not True or set(result) != {'active'}:
                raise TokenVerificationUnavailable(
                    'RokoRAG returned an invalid authentication response', response.status_code
                )
        except TokenVerificationUnavailable:
            raise
        except httpx.HTTPError as error:
            logger.warning('RokoRAG token verification transport failed: %s', type(error).__name__, exc_info=True)
            status_code = getattr(getattr(error, 'response', None), 'status_code', None)
            raise TokenVerificationUnavailable(
                'RokoRAG authentication transport is unavailable', status_code
            ) from error
        except ValueError as error:
            logger.warning('RokoRAG token verification response was invalid: %s', type(error).__name__, exc_info=True)
            raise TokenVerificationUnavailable(
                'RokoRAG returned an invalid authentication response', response.status_code
            ) from error
        return AccessToken(token=token, client_id='rokorag-' + ('chatgpt' if self.settings.provider == 'openai' else self.settings.provider), scopes=['rokorag.search'],
                           resource=self.settings.resource)

