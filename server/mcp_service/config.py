# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import os
from dataclasses import dataclass
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Settings:
    backend_url: str
    host: str = "127.0.0.1"
    port: int = 8025
    auth_mode: str = 'native_single_user'
    issuer: str = ''
    resource: str = ''
    provider: str = 'openai'

    def __post_init__(self):
        from shared.chat_providers import provider_path, public_origin
        provider_path(self.provider)
        if self.provider == 'direct':
            from shared.source_documents import https_origin
            object.__setattr__(self, 'issuer', https_origin(self.issuer))
            if self.resource and self.resource != self.issuer + '/mcp':
                raise ValueError('Direct resource must match the public MCP URL')
        if self.provider in {'claude', 'openai'}:
            object.__setattr__(self, 'issuer', public_origin(self.issuer))
            if self.resource and self.resource != self.issuer.rstrip('/') + '/mcp':
                raise ValueError('Chat resource must match its public MCP URL')
        if not self.resource:
            object.__setattr__(self, 'resource', self.issuer.rstrip('/') + '/mcp')

    @classmethod
    def from_env(cls):
        mode = os.environ.get('MCP_AUTH_MODE', 'native_single_user')
        if mode != 'native_single_user':
            raise ValueError('Search requires supported authorization; only native_single_user is implemented')
        issuer = os.environ.get('ROKORAG_CHAT_ISSUER', '').rstrip('/')
        resource = os.environ.get('ROKORAG_CHAT_RESOURCE', '').rstrip('/') or issuer + '/mcp'
        if mode == 'native_single_user':
            parsed_issuer = urlsplit(issuer)
            parsed_resource = urlsplit(resource)
            if (parsed_issuer.scheme != 'https' or not parsed_issuer.hostname
                    or parsed_issuer.username or parsed_issuer.password or parsed_issuer.query or parsed_issuer.fragment):
                raise ValueError('ROKORAG_CHAT_ISSUER must be an HTTPS URL')
            if (parsed_resource.scheme != 'https' or not parsed_resource.hostname
                    or parsed_resource.username or parsed_resource.password or parsed_resource.query or parsed_resource.fragment):
                raise ValueError('ROKORAG_CHAT_RESOURCE must be an HTTPS URL')
        url = os.environ.get("ROKORAG_SEARCH_URL", "http://127.0.0.1:8000").rstrip("/")
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("ROKORAG_SEARCH_URL must be an HTTP(S) backend URL without credentials")
        return cls(url, os.environ.get("ROKORAG_MCP_HOST", "127.0.0.1"),
                   int(os.environ.get("ROKORAG_MCP_PORT", "8025")), mode, issuer, resource,
                   os.environ.get('ROKORAG_CHAT_PROVIDER', 'openai'))
