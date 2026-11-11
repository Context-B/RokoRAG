# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import json
import httpx
from pydantic import BaseModel, ConfigDict, Field
from uuid import UUID
from shared import search_trace
from shared.document_listing import DocumentListInput, DocumentListResult
from shared.document_retrieval import DocumentGetInput, DocumentGetResult
from shared.document_filters import Extensions
from shared.collections import CollectionListInput, CollectionListResult
from shared.search_contract import SearchControls, SearchCoverage
from mcp_service.errors import BackendFailure


class Source(BaseModel):
    name: str
    path: str
    source_url: str | None = None


class Hit(BaseModel):
    collection_id: UUID | None = None
    shortened: bool = False
    document_id: UUID
    chunk_id: UUID
    chunk_index: int
    text: str
    source: Source
    score: float


class SearchResult(SearchCoverage):
    request_id: UUID
    results: list[Hit] = Field(max_length=50)
    truncated: bool
    subject_verified: bool = False


class SearchInput(SearchControls):
    pass


class SearchBackendError(BackendFailure):
    pass


class SearchClient:
    async def list_collections(self, name_contains='', limit=25, cursor=None, token=None):
        request = CollectionListInput(name_contains=name_contains, limit=limit, cursor=cursor).model_dump()
        return await self._request('/api/v1/collections/list', request, token, CollectionListResult, 'collection listing')

    async def get_source_document(self, document_id, token=None):
        from shared.source_documents import SourceDocumentInput, SourceDocumentResult
        request = SourceDocumentInput(document_id=document_id).model_dump(mode='json')
        try:
            return await self._request('/api/v1/documents/source', request, token, SourceDocumentResult, 'source lookup')
        except SearchBackendError as error:
            if error.status_code == 503:
                raise SearchBackendError('Source document links are disabled or unavailable. Check Chat clients → Citation URLs, '
                                         'Native connectivity, and matching Native/Docker versions.', 503) from error
            raise

    def __init__(self, settings, transport=None):
        self.settings = settings
        self.transport = transport

    async def search(self, query: str, limit: int = 10, token: str | None = None, extensions=None,
                     max_tokens=8000, max_excerpts_per_document=2, exclude_document_ids=None, collection_ids=None) -> SearchResult:
        request = SearchInput(query=query, limit=limit, extensions=[] if extensions is None else extensions,
            max_tokens=max_tokens, max_excerpts_per_document=max_excerpts_per_document,
            exclude_document_ids=exclude_document_ids or [], collection_ids=collection_ids or []).model_dump(mode='json')
        return await self._request('/api/v1/search', request, token, SearchResult, 'search')

    async def list_documents(self, name_contains: str = '', path_prefix: str = '', limit: int = 25,
                             cursor: str | None = None, token: str | None = None, extensions=None, collection_ids=None) -> DocumentListResult:
        request = DocumentListInput(name_contains=name_contains, path_prefix=path_prefix,
                                    limit=limit, cursor=cursor, extensions=[] if extensions is None else extensions,
                                    collection_ids=collection_ids or []).model_dump(mode='json')
        return await self._request('/api/v1/documents/list', request, token, DocumentListResult, 'listing')

    async def get_document(self, document_id: str, cursor: str | None = None,
                           max_chars: int = 16000, token: str | None = None) -> DocumentGetResult:
        request = DocumentGetInput(document_id=document_id, cursor=cursor, max_chars=max_chars).model_dump(mode='json')
        return await self._request('/api/v1/documents/get', request, token, DocumentGetResult, 'document retrieval')

    async def _request(self, path, request, token, result_type, operation):
        if not token or len(token) > 16384 or any(c.isspace() for c in token):
            raise SearchBackendError('Authenticated RokoRAG connection required', 401)
        headers = {'Authorization': 'Bearer ' + token, 'X-RokoRAG-Chat-Provider': self.settings.provider}
        if self.settings.provider == 'direct':
            from mcp_service.local_client import current
            headers['X-RokoRAG-Local-Client'] = current()
        if search_trace.request_id():
            headers['X-RokoRAG-Search-Trace'] = search_trace.request_id()
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(90, connect=5),
                                         transport=self.transport) as client:
                async with client.stream("POST", self.settings.backend_url + path, json=request, headers=headers) as response:
                    search_trace.emit('mcp.backend_status', status=response.status_code)
                    if response.status_code != 200:
                        if response.status_code == 404 and operation in {'search', 'listing'}:
                            raise SearchBackendError('One or more requested collections are unavailable', 404, response.headers.get('retry-after'))
                        raise SearchBackendError(f"RokoRAG {operation} failed (HTTP {response.status_code})",
                                                 response.status_code, response.headers.get('retry-after'))
                    body = bytearray()
                    async for data in response.aiter_bytes():
                        body.extend(data)
                        if len(body) > 512_000:
                            raise SearchBackendError(f"RokoRAG {operation} response exceeds the allowed size")
            if operation == 'search':
                search_trace.emit('mcp.backend_body', body=body.decode('utf-8', errors='replace'))
            return result_type.model_validate(json.loads(body))
        except httpx.TimeoutException as error:
            raise SearchBackendError(
                f"RokoRAG {operation} timed out; check backend availability", 504
            ) from error
        except httpx.ConnectError as error:
            raise SearchBackendError(
                "Cannot connect to RokoRAG; check ROKORAG_SEARCH_URL and that the backend is running"
            ) from error
        except httpx.HTTPError as error:
            raise SearchBackendError(f"RokoRAG {operation} transport failed; check backend connectivity", 502) from error
        except ValueError as error:
            raise SearchBackendError(
                f"RokoRAG returned an invalid {operation} response; check that ROKORAG_SEARCH_URL points to the backend API", 502
            ) from error
