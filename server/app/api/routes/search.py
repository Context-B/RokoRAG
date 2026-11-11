# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import os
import logging
import traceback
from pathlib import Path
from fastapi import APIRouter, HTTPException, Header
from app.schemas.search import SearchRequest
from app.services.search_service import SearchService, SearchNotReady
from shared.embedding_policy import EmbeddingInputTooLong
from shared import search_trace

router = APIRouter()
logger = logging.getLogger(__name__)


def _safe_exception_diagnostic(error: Exception) -> str:
    """Describe the failure path without rendering exception messages or locals."""
    chain, seen = [], set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen and len(chain) < 4:
        seen.add(id(current))
        item = type(current).__name__
        for attribute in ('status_code', 'code', 'sqlstate'):
            value = getattr(current, attribute, None)
            if isinstance(value, (int, str)) and value:
                item += f' {attribute}={value}'
                break
        frames = traceback.extract_tb(current.__traceback__)
        if frames:
            frame = frames[-1]
            item += f' at {Path(frame.filename).name}:{frame.lineno}:{frame.name}'
        chain.append(item)
        current = current.__cause__ or current.__context__
    return ' <- '.join(chain)


@router.post('/api/v1/search')
def search(request: SearchRequest, authorization: str = Header(default=''), x_rokorag_chat_provider: str = Header(default='openai'),
           x_rokorag_search_trace: str = Header(default=''), x_rokorag_local_client: str = Header(default='claude')):
    provider = x_rokorag_chat_provider if isinstance(x_rokorag_chat_provider, str) else 'openai'
    from shared.chat_setup import observation_attempts, citation_documents
    local_client = 'chatgpt' if x_rokorag_local_client == 'chatgpt' else 'claude'
    attempts = observation_attempts(provider, local_client)
    with search_trace.scope(provider, x_rokorag_search_trace):
        search_trace.emit('api.request', query=request.query, limit=request.limit)
        try:
            result = _search(request, authorization, provider)
            from shared.chat_setup import observe
            observe(provider, 'search', token=authorization.partition(' ')[2], documents=citation_documents(result), attempts=attempts, local_client=local_client)
            search_trace.result('api.response', result)
            return result
        except Exception as error:
            search_trace.emit('api.error', diagnostic=_safe_exception_diagnostic(error),
                              status=getattr(error, 'status_code', None))
            raise


def _search(request, authorization, x_rokorag_chat_provider):
    from app.services.collection_service import CollectionUnavailable
    try:
        if os.environ.get('MCP_AUTH_MODE', 'native_single_user') != 'native_single_user':
            raise HTTPException(503, 'Supported chat authorization is required')
        auth, token = native_identity(authorization, x_rokorag_chat_provider)
        from app.services.source_document_service import add_citations
        return add_citations(SearchService().search_authorized(request, token, auth), provider=x_rokorag_chat_provider)
    except HTTPException:
        raise
    except SearchNotReady as error:
        raise HTTPException(409, str(error)) from None
    except CollectionUnavailable as error:
        raise HTTPException(404, str(error)) from None
    except EmbeddingInputTooLong as error:
        raise HTTPException(422, str(error)) from None
    except Exception as error:
        # No query text, credentials, SID, raw provider response or DB values in logs.
        logger.error('Search dependency failed: %s', _safe_exception_diagnostic(error))
        raise HTTPException(503, 'Search dependencies are unavailable') from None


def native_identity(header, provider='openai'):
    from app.services.chat_authorization import ChatAuthorization, ChatAuthenticationError
    from app.services.native_storage_service import NativeStorageError
    scheme, _, token = header.partition(' ')
    if scheme.lower() != 'bearer' or not token:
        raise HTTPException(401, 'RokoRAG access token required')
    if provider not in {'openai', 'claude', 'direct'}:
        raise HTTPException(401, 'Unknown chat provider')
    auth = ChatAuthorization(provider=provider)
    try:
        auth.validate(token)
    except ChatAuthenticationError:
        raise HTTPException(401, 'Invalid or inactive RokoRAG connection') from None
    except NativeStorageError as error:
        raise HTTPException(401 if error.status == 401 else 503,
                            'Native authentication unavailable or denied') from None
    return auth, token


@router.post('/api/v1/search/authenticate')
def authenticate(authorization: str = Header(default=''), x_rokorag_chat_provider: str = Header(default='openai')):
    if os.environ.get('MCP_AUTH_MODE', 'native_single_user') != 'native_single_user':
        raise HTTPException(404)
    native_identity(authorization, x_rokorag_chat_provider)
    return {'active': True}
