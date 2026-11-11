# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC
import logging
import os
from uuid import UUID
import grpc
from app.services.native_storage_service import NativeStorageService, NativeStorageError
from app.services.document_retrieval_service import DocumentRetrievalRepository, DocumentUnavailable
from app.services.native_file_service import split_native_path
from shared.source_documents import SourceDocumentSettings, SourceDocumentResult
from rokorag.native.v1 import common_pb2, file_authorization_pb2 as pb, file_authorization_pb2_grpc as rpc


def browser(operation, **kwargs):
    return NativeStorageService()._exchange('POST', '/documents/browser', {'operation': operation, **kwargs}, limit=65536)


def citation_origin(provider='claude'):
    if os.environ.get('MCP_DOCUMENT_AUTHZ_STUB') == 'true':
        return None
    try:
        settings = SourceDocumentSettings().get(provider) if provider == 'openai' else SourceDocumentSettings().get()
        if provider == 'direct':
            from shared.direct_mcp import active_configuration, origin
            active_configuration()
            settings['effective_origin'] = origin()
        if settings['enabled'] and settings['effective_origin'] and browser('status').get('supported') is True:
            if provider != 'direct':
                from shared.chat_providers import public_origin
                return public_origin(settings['effective_origin'])
            return settings['effective_origin']
    except (NativeStorageError, ValueError, KeyError, RuntimeError):
        logging.getLogger(__name__).warning('Source citation configuration or Native capability unavailable.')
    return None


def add_citations(result, provider='claude'):
    origin = citation_origin(provider)
    if not origin:
        return result
    if isinstance(result, dict):
        for item in result.get('results', []):
            item.get('source', item)['source_url'] = f"{origin}/d/{UUID(str(item['document_id']))}"
        return result
    for item in getattr(result, 'results', [result]):
        target = getattr(item, 'source', item)
        target.source_url = f'{origin}/d/{item.document_id}'
    return result


class SourceDocuments:
    def __init__(self, repository=None):
        self.repository = repository or DocumentRetrievalRepository()

    def locate(self, document_id):
        document = self.repository.document(UUID(str(document_id)))
        location = split_native_path(document[2]) if document else None
        if not location:
            raise DocumentUnavailable()
        return document, location

    def lookup(self, document_id, token, authorization):
        authorization.trace_files = False
        document, location = self.locate(document_id)
        if authorization.allow_all_documents:
            raise DocumentUnavailable()  # Test bypasses must never produce source links.
        if authorization.authorize(token, [{'sourceId': location[0], 'path': location[1]}]) != [True]:
            raise DocumentUnavailable()
        authorization.validate(token)
        origin = citation_origin(getattr(authorization, 'provider', 'claude'))
        if not origin:
            raise NativeStorageError('Citation URLs are disabled or unavailable.', 503)
        return SourceDocumentResult(document_id=document[0], name=document[1], source_url=f'{origin}/d/{document[0]}')

    def open(self, document_id, session, range_header='', head=False, if_range=''):
        document, location = self.locate(document_id)
        channel = grpc.insecure_channel(os.environ.get('NATIVE_AGENT_AUTHZ_ADDRESS', 'native-gateway:7445'),
                                        options=(('grpc.default_authority', 'localhost'),))
        stream = rpc.FileAuthorizationStub(channel).ReadSourceDocument(pb.ReadSourceDocumentRequest(
            access_token=session, path=common_pb2.RelativePath(source_id=location[0], value=location[1]),
            range=range_header, metadata_only=head, if_range=if_range), timeout=1800)
        try:
            metadata = next(stream)
            if metadata.data or metadata.offset + metadata.length > metadata.size:
                raise NativeStorageError('Invalid Native stream metadata.', 502)
        except BaseException:
            stream.cancel()
            channel.close()
            raise

        def chunks():
            remaining = metadata.length
            try:
                for part in stream:
                    if not part.data or len(part.data) > remaining:
                        raise NativeStorageError('Invalid Native file stream.', 502)
                    remaining -= len(part.data)
                    yield part.data
                if remaining and not head:
                    raise NativeStorageError('Incomplete Native file stream.', 502)
            finally:
                close()

        def close():
            stream.cancel()
            channel.close()
        return document[1], metadata, chunks(), close
