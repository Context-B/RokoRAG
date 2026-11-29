# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Serve authenticated document tools and report returned citations to chat setup.

The API routes read authorized content via the document services and record
verification evidence in PostgreSQL for active chat setup attempts.
"""
import logging
import os

from fastapi import APIRouter, Header, HTTPException

from app.api.routes.search import native_identity, _safe_exception_diagnostic
from app.services.chat_authorization import ChatAuthenticationError
from app.services.document_listing_service import DocumentListingService, InvalidListingCursor
from app.services.native_storage_service import NativeStorageError
from app.services.source_document_service import add_citations, SourceDocuments
from shared.source_documents import SourceDocumentInput, SourceDocumentResult
from shared import chat_setup, search_trace
from shared.document_listing import DocumentListInput, DocumentListResult
from shared.document_retrieval import DocumentGetInput, DocumentGetResult
from shared.collections import CollectionListInput, CollectionListResult
from app.services.collection_service import CollectionService, CollectionUnavailable, InvalidCollectionCursor
from app.services.document_retrieval_service import (
    DocumentRetrievalService, DocumentUnavailable, InvalidDocumentCursor, DocumentChanged,
)

router = APIRouter()
logger = logging.getLogger(__name__)


def _record_citations(result, provider, token, attempts, local_client):
    """Record an authenticated desktop lookup and its links, or remote citation evidence."""
    documents = chat_setup.citation_documents(result)
    if provider == 'direct':
        chat_setup.observe(provider, 'search', token=token, documents=documents, attempts=attempts, local_client=local_client)
    elif documents:
        chat_setup.observe(provider, 'source', token=token, documents=documents, attempts=attempts)


@router.post('/api/v1/documents/get', response_model=DocumentGetResult)
def get_document(request: DocumentGetInput, authorization: str = Header(default=''),
                 x_rokorag_chat_provider: str = Header(default='openai'),
                 x_rokorag_search_trace: str = Header(default=''), x_rokorag_local_client: str = Header(default='claude')):
    """Return indexed text and observe only original citations issued by this request."""
    local_client = 'chatgpt' if x_rokorag_local_client == 'chatgpt' else 'claude'
    attempts = chat_setup.observation_attempts(x_rokorag_chat_provider, local_client)
    with search_trace.scope(x_rokorag_chat_provider, x_rokorag_search_trace):
        try:
            if os.environ.get('MCP_AUTH_MODE', 'native_single_user') != 'native_single_user':
                raise HTTPException(503, 'Supported chat authorization is required')
            auth, token = native_identity(authorization, x_rokorag_chat_provider)
            result = add_citations(DocumentRetrievalService().get_authorized(request, token, auth), provider=x_rokorag_chat_provider)
            if attempts:
                _record_citations(result, x_rokorag_chat_provider, token, attempts, local_client)
            return result
        except HTTPException:
            raise
        except DocumentUnavailable:
            raise HTTPException(404, 'Document unavailable') from None
        except InvalidDocumentCursor:
            raise HTTPException(422, 'Invalid or expired document cursor') from None
        except DocumentChanged:
            raise HTTPException(409, 'Document changed; restart retrieval without a cursor') from None
        except ChatAuthenticationError:
            raise HTTPException(401, 'Invalid or inactive RokoRAG connection') from None
        except NativeStorageError as error:
            raise HTTPException(401 if error.status == 401 else 503, 'Native authentication unavailable or denied') from None
        except Exception as error:
            logger.error('Document retrieval dependency failed: %s', _safe_exception_diagnostic(error))
            raise HTTPException(503, 'Document retrieval dependencies are unavailable') from None


@router.post('/api/v1/documents/list', response_model=DocumentListResult)
def list_documents(request: DocumentListInput, authorization: str = Header(default=''),
                   x_rokorag_chat_provider: str = Header(default='openai'),
                   x_rokorag_search_trace: str = Header(default=''), x_rokorag_local_client: str = Header(default='claude')):
    """Return authorized document metadata and observe original citations in the result."""
    local_client = 'chatgpt' if x_rokorag_local_client == 'chatgpt' else 'claude'
    attempts = chat_setup.observation_attempts(x_rokorag_chat_provider, local_client)
    with search_trace.scope(x_rokorag_chat_provider, x_rokorag_search_trace):
        try:
            if os.environ.get('MCP_AUTH_MODE', 'native_single_user') != 'native_single_user':
                raise HTTPException(503, 'Supported chat authorization is required')
            auth, token = native_identity(authorization, x_rokorag_chat_provider)
            auth.trace_files = False
            result = add_citations(DocumentListingService().list_authorized(request, token, auth), provider=x_rokorag_chat_provider)
            if attempts:
                _record_citations(result, x_rokorag_chat_provider, token, attempts, local_client)
            return result
        except HTTPException:
            raise
        except InvalidListingCursor as error:
            raise HTTPException(422, str(error)) from None
        except CollectionUnavailable as error:
            raise HTTPException(404, str(error)) from None
        except ChatAuthenticationError:
            raise HTTPException(401, 'Invalid or inactive RokoRAG connection') from None
        except NativeStorageError as error:
            raise HTTPException(401 if error.status == 401 else 503,
                                'Native authentication unavailable or denied') from None
        except Exception as error:
            logger.error('Document listing dependency failed: %s', _safe_exception_diagnostic(error))
            raise HTTPException(503, 'Document listing dependencies are unavailable') from None


@router.post('/api/v1/collections/list', response_model=CollectionListResult)
def list_collections(request: CollectionListInput, authorization: str = Header(default=''),
                     x_rokorag_chat_provider: str = Header(default='openai')):
    try:
        if os.environ.get('MCP_AUTH_MODE', 'native_single_user') != 'native_single_user':
            raise HTTPException(503, 'Supported chat authorization is required')
        auth, token = native_identity(authorization, x_rokorag_chat_provider)
        return CollectionService().list_authorized(request, token, auth)
    except HTTPException:
        raise
    except InvalidCollectionCursor as error:
        raise HTTPException(422, str(error)) from None
    except ChatAuthenticationError:
        raise HTTPException(401, 'Invalid or inactive RokoRAG connection') from None
    except NativeStorageError as error:
        raise HTTPException(401 if error.status == 401 else 503, 'Native authentication unavailable or denied') from None
    except Exception as error:
        logger.error('Collection listing dependency failed: %s', _safe_exception_diagnostic(error))
        raise HTTPException(503, 'Collection listing dependencies are unavailable') from None


@router.post('/api/v1/documents/source', response_model=SourceDocumentResult)
def get_source_document(request: SourceDocumentInput, authorization: str = Header(default=''),
                        x_rokorag_chat_provider: str = Header(default='openai'),
                        x_rokorag_local_client: str = Header(default='claude')):
    local_client = 'chatgpt' if x_rokorag_local_client == 'chatgpt' else 'claude'
    attempts = chat_setup.observation_attempts(x_rokorag_chat_provider, local_client)
    auth, token = native_identity(authorization, x_rokorag_chat_provider)
    try:
        result = SourceDocuments().lookup(request.document_id, token, auth)
        chat_setup.observe(x_rokorag_chat_provider, 'source', token=token, document=str(request.document_id), attempts=attempts, local_client=local_client)
        return result
    except DocumentUnavailable:
        raise HTTPException(404, 'Document unavailable') from None
    except ChatAuthenticationError:
        raise HTTPException(401, 'Sign in again') from None
    except NativeStorageError as error:
        raise HTTPException(error.status, 'Source document access unavailable') from None
