"""Validate Native chat credentials and authorize candidate files through gRPC.

ChatAuthorization supplies the validation and batch-read interface used by
retrieval. Its document-browser subclass uses the same Native file checks.
"""
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import logging
import os
from uuid import UUID

import grpc
from shared import search_trace

from app.services.native_storage_service import NativeStorageService
from rokorag.native.v1 import common_pb2, file_authorization_pb2, file_authorization_pb2_grpc


class ChatAuthenticationError(Exception):
    pass


class ChatAuthorization:
    def __init__(self, client=None, authorization_stub=None, provider='openai'):
        self.client = client or NativeStorageService()
        self.authorization_stub = authorization_stub
        self.provider = provider
        self.validated = False
        self.trace_files = True
        # Test fixtures inject an authorization_stub; deployed configuration can
        # never replace per-file Native authorization with an allow-all policy.
        self.allow_all_documents = False

    def validate(self, token):
        from shared.chat_providers import provider_path
        self.validated = False
        if self.provider == 'direct':
            from shared.direct_mcp import active_configuration
            try:
                active_configuration()
            except (ValueError, RuntimeError):
                raise ChatAuthenticationError() from None
        if not isinstance(token, str) or not token or len(token) > 16384 or any(c.isspace() for c in token):
            raise ChatAuthenticationError()
        body = {'token': token}
        result = self.client.request('POST', '/chat' + provider_path(self.provider) + '/validate', body)
        if not isinstance(result, dict) or result != {'active': True}:
            raise ChatAuthenticationError()
        self.validated = True

    def authorize(self, token, files):
        search_trace.emit('authorization.request', provider=self.provider, files=files if self.trace_files else None,
                          batch_size=len(files), stub=self.allow_all_documents)
        if not self.validated or not 1 <= len(files) <= 1000:
            raise ChatAuthenticationError()
        try:
            items = [file_authorization_pb2.AuthorizationItem(
                item_id=str(index),
                path=common_pb2.RelativePath(
                    source_id=str(UUID(str(file['sourceId']))),
                    value=file['path']),
                requested_access='read') for index, file in enumerate(files)]
        except (KeyError, TypeError, ValueError):
            raise ChatAuthenticationError() from None
        request = file_authorization_pb2.AuthorizeChatBatchRequest(
            provider=self.provider, access_token=token, items=items)
        channel = None
        try:
            stub = self.authorization_stub
            if stub is None:
                address = os.environ.get('NATIVE_AGENT_AUTHZ_ADDRESS',
                                         'native-gateway:7445')
                options = (("grpc.default_authority", "localhost"),) if address.startswith('unix:') else ()
                channel = grpc.insecure_channel(address, options=options)
                stub = file_authorization_pb2_grpc.FileAuthorizationStub(channel)
            response = stub.AuthorizeChatBatch(request, timeout=float(
                os.environ.get('NATIVE_AGENT_AUTHZ_TIMEOUT_SECONDS', '30')))
        except grpc.RpcError as error:
            search_trace.emit('authorization.rpc_error', status=error.code().name,
                              details=error.details() if self.trace_files else None)
            raise ChatAuthenticationError() from None
        except ValueError:
            raise ChatAuthenticationError() from None
        finally:
            request.ClearField('access_token')
            if channel is not None:
                channel.close()
        search_trace.emit('authorization.response', decisions=[{
            'item_id': item.item_id, 'result': item.result, 'reason': item.reason,
        } for item in response.decisions] if self.trace_files else None)
        if (len(response.decisions) != len(files)
                or [decision.item_id for decision in response.decisions]
                != [str(index) for index in range(len(files))]):
            raise ChatAuthenticationError()
        return [decision.result == file_authorization_pb2.AUTHORIZATION_RESULT_ALLOW
                for decision in response.decisions]
