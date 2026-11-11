# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC
"""Explicit public MCP metadata. Repository and storage metadata never pass through."""
from uuid import UUID
from urllib.parse import urlsplit
import ipaddress
import re
from pydantic import BaseModel, Field
from shared.document_retrieval import DocumentSegment
from shared.model_sources import ModelSourceStore
from shared.search_contract import SearchCoverage


def https_origin(value):
    value = value.strip().rstrip('/')
    parsed = urlsplit(value)
    if (len(value) > 2048 or parsed.scheme != 'https' or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.path or parsed.query or parsed.fragment
            or any(c.isspace() or ord(c) < 32 for c in value)):
        raise ValueError('Enter an HTTPS address without a path, query, or credentials.')
    host = parsed.hostname.encode('idna').decode('ascii').lower()
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label) for label in host.split('.')):
            raise ValueError('Enter a valid HTTPS hostname.')
    port = parsed.port
    if port == 0:
        raise ValueError('Enter a valid HTTPS port.')
    authority = '[' + host + ']' if ':' in host else host
    if port is not None and port != 443:
        authority += ':' + str(port)
    return 'https://' + authority


class SourceDocumentSettings(ModelSourceStore):
    def get(self, provider='claude'):
        result = self.query('SELECT enabled,origin FROM ai.source_document_settings WHERE singleton')[0]
        result['effective_origin'] = result['origin']
        if provider == 'openai' or not result['origin']:
            rows = self.query("SELECT public_origin FROM ai.chat_clients WHERE provider=%s AND enabled AND public_origin<>''", (provider,))
            if len(rows) == 1:
                result['effective_origin'] = rows[0]['public_origin']
        if result['effective_origin']:
            result['effective_origin'] = https_origin(result['effective_origin'])
        return result

    def save(self, enabled, origin):
        origin = https_origin(origin) if origin.strip() else ''
        self.query('UPDATE ai.source_document_settings SET enabled=%s,origin=%s WHERE singleton',
                   (enabled, origin), fetch=False)


class SourceDocumentInput(BaseModel):
    document_id: UUID


class PublicSource(BaseModel):
    name: str
    source_url: str | None = None


class PublicHit(BaseModel):
    collection_id: UUID | None = None
    shortened: bool = False
    document_id: UUID
    chunk_id: UUID
    chunk_index: int
    text: str
    source: PublicSource
    score: float


class PublicSearchResult(SearchCoverage):
    results: list[PublicHit] = Field(max_length=50)
    truncated: bool


class SourceDocumentResult(PublicSource):
    document_id: UUID


class PublicListedDocument(SourceDocumentResult):
    collection_id: UUID | None = None


class PublicDocumentList(BaseModel):
    results: list[PublicListedDocument] = Field(max_length=100)
    next_cursor: str | None = None


class PublicDocumentText(SourceDocumentResult):
    segments: list[DocumentSegment] = Field(max_length=100)
    next_cursor: str | None = None
