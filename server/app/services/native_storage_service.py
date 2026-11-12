# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Apply PostgreSQL-owned root configuration to the paired Native Agent."""
from __future__ import annotations

import json
import logging
import os
import re
from http.client import HTTPException as HttpProtocolError
from urllib.parse import urlencode
from uuid import UUID

from shared.native_gateway import GatewayClient as PairingClient
from app.services.native_root_hydration import NativeRootHydrationError, hydrate_native_roots


logger = logging.getLogger(__name__)

_CONNECTIVITY_MESSAGES = {
    'ACCESS_DENIED': 'The Native Agent does not have permission to read this location.',
    'PATH_NOT_FOUND': 'The folder or share could not be found. Check its path.',
    'ROOT_UNAVAILABLE': 'The drive or share is not currently available to the Native Agent.',
    'CREDENTIAL_REQUIRED': 'The Native Agent needs credentials to access this share.',
    'CREDENTIAL_REJECTED': 'The share did not accept the saved credentials.',
    'IO_ERROR': 'The Native Agent could not read this location. Check the drive or network connection.',
    'PROBE_TIMED_OUT': 'The connectivity check is taking longer than expected. Refresh to see its status.',
    'INVALID_PATH': 'The configured path is invalid.',
    'PROVIDER_PATH_MISMATCH': 'This path does not match the selected location type.',
    'PLATFORM_UNSUPPORTED': 'This location type requires a Windows Native Agent.',
    'PROVIDER_ERROR': 'The Native Agent could not complete the connectivity check.',
    'RESTART_REQUIRES_ACTIVATION': 'The Native Agent restarted and is reconnecting this location.',
    'ACTIVATION_INTERRUPTED': 'The connectivity check was interrupted. Retry the connection.',
}


def connectivity_message(reason: str | None) -> str | None:
    if not reason:
        return None
    return _CONNECTIVITY_MESSAGES.get(reason, reason.replace('_', ' ').capitalize())


def native_storage_enabled() -> bool:
    return bool(os.environ.get('ROKORAG_NATIVE_GATEWAY_URL')) or os.environ.get('NATIVE_AGENT_CLIENT_MODE') == 'grpc'


class NativeStorageError(RuntimeError):
    def __init__(self, message: str, status: int = 503):
        super().__init__(message)
        self.status = status


class NativeConfigurationPending(NativeStorageError):
    """Native is waiting for RokoRAG's automatic configuration push."""


class NativeStorageService:
    def recovery_status(self) -> dict:
        # Observation must never hydrate as a side effect.
        return self._exchange('GET', '/recovery')

    def request(self, method: str, suffix: str = '', body: dict | None = None, *, limit: int = 1024 * 1024):
        if not (method == 'PUT' and suffix == '/configuration'):
            self.ensure_hydrated()
        return self._exchange(method, suffix, body, limit=limit)

    def _exchange(self, method: str, suffix: str = '', body: dict | None = None, *, limit: int = 1024 * 1024):
        try:
            client = PairingClient()
            status, raw = client.exchange(method, '/controller/v1/storage-sources' + suffix, body, limit=limit)
            if status not in (200, 201):
                messages = {
                    400: 'The Native Agent rejected the source settings. Check the path, provider, and authentication.',
                    401: 'The Native Agent no longer authorizes this controller. Restore or renew its pairing.',
                    404: 'The source or controller storage API was not found. Refresh the list and check the Native Agent version.',
                    409: (
                        "Native's configuration conflicts with RokoRAG's. If you recently restored the system "
                        'from a backup, restart the Windows Native Agent service, then close and reopen this dialog. '
                        'Refreshing alone will not resolve a restore-related conflict.'
                        if method == 'PUT' and suffix == '/configuration' else
                        'This source changed in another operation. Refresh and try again.'
                    ),
                    412: ('RokoRAG could not read this file from its watched root. Confirm that the root is Active, '
                          'the file still exists at the displayed path, and the Native Agent account can read it; '
                          'then run Sync again. Paths through junctions or symbolic links cannot be indexed.'),
                }
                raise NativeStorageError(messages.get(status, 'The Native Agent could not complete the storage operation.'),
                                         status if (suffix.startswith('/documents/') and 400 <= status <= 599) or (suffix.startswith('/chat') and suffix.endswith('/oauth') and 400 <= status <= 599) or status in (400, 404, 409, 412) or
                                         (status == 401 and suffix.startswith('/chat') and suffix.endswith('/validate')) else 503)
            return json.loads(raw)
        except NativeStorageError:
            raise
        except (OSError, ValueError, KeyError, TypeError, HttpProtocolError) as error:
            logger.exception('Native storage request failed before a valid response was received.')
            raise NativeStorageError(
                'Cannot securely reach the Native Agent. Check connectivity and the saved pairing identity.'
            ) from error

    def ensure_hydrated(self) -> dict:
        from app.dataservices.native_root_configuration_service import NativeRootConfigurationService
        try:
            return hydrate_native_roots(NativeRootConfigurationService().get_snapshot, self._exchange)
        except NativeRootHydrationError as error:
            raise NativeStorageError(str(error)) from None

    def download_content(self, source_id: str, path: str, etag: str, destination, *, offset: int = 0, progress=None):
        try:
            self.ensure_hydrated()
            suffix = f'/{UUID(str(source_id))}/files/content?' + urlencode({'path': path})
            headers = {
                'Accept': 'application/octet-stream',
                'Range': f'bytes={offset}-',
                'If-Match': f'"{etag}"',
            }
            client = PairingClient()
            status, response_headers, error_body, written = client.exchange_stream(
                'GET', '/controller/v1/storage-sources' + suffix, destination,
                headers=headers, progress=(lambda count: progress(offset + count)) if progress else None)
            if status != 206:
                messages = {
                    401: 'The Native Agent no longer authorizes this controller. Restore or renew its pairing.',
                    404: 'The source or controller storage API was not found. Refresh the list and check the Native Agent version.',
                    412: 'The Native file changed while being transferred. Retry indexing.',
                    416: 'The Native Agent rejected an invalid file range.',
                    428: 'The Native Agent requires a verified file identity before transfer.',
                }
                raise NativeStorageError(messages.get(status, 'The Native Agent could not transfer the file.'),
                                         status if status in messages else 503)
            match = re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)', response_headers.get('content-range', ''))
            if (not match or int(match.group(1)) != offset or int(match.group(2)) + 1 - offset != written
                    or response_headers.get('etag') != f'"{etag}"'):
                raise NativeStorageError('The Native Agent returned an invalid binary file response.')
            return {'offset': offset, 'next_offset': offset + written, 'size': int(match.group(3)),
                    'etag': etag, 'bytes_written': written}
        except NativeStorageError:
            raise
        except (OSError, ValueError, KeyError, TypeError, HttpProtocolError) as error:
            logger.exception('Native file transfer failed before a valid response was received.')
            raise NativeStorageError('Cannot securely transfer the Native file. Check connectivity and retry.') from error

    @staticmethod
    def source(value: dict) -> dict:
        try:
            lifecycle = value['lifecycle']
            if lifecycle not in {'Inactive', 'Pending', 'Active', 'Failed', 'Removed'}:
                raise ValueError()
            revision = value['revision']
            if type(revision) is not int or revision < 0:
                raise ValueError()
            provider = value['provider']
            source_type = {'LocalNtfs': 'local_ntfs', 'Smb': 'smb'}[provider]
            if value['locatorKind'] == 'MappedDrive':
                source_type = 'mapped_drive'
            reason = value.get('activationReasonCode')
            status = value.get('status') or {}
            displayed_lifecycle = 'Disconnected' if lifecycle == 'Failed' else lifecycle
            return dict(source_id=str(UUID(value['sourceId'])), display_name=value['displayName'],
                source_type=source_type, source_location=value['configuredPath'], watched_folder_count=0,
                health_status='healthy' if lifecycle == 'Active' else 'unavailable',
                health_message=connectivity_message(reason),
                lifecycle=displayed_lifecycle, revision=revision, is_native=True, can_browse=lifecycle == 'Active',
                probe_message=connectivity_message(status.get('reasonCode')) or '',
                probe_succeeded=status.get('health') == 'Healthy' if status else None,
                credentials_required=reason == 'CREDENTIAL_REQUIRED')
        except (KeyError, TypeError, ValueError, AttributeError):
            raise NativeStorageError('The Native Agent returned an incompatible storage-source response.') from None

    def list_sources(self) -> list[dict]:
        values = self.request('GET')
        if not isinstance(values, list):
            raise NativeStorageError('The Native Agent returned an incompatible source list.')
        return [self.source(value) for value in values]

    @staticmethod
    def settings(values) -> dict:
        providers = {'local_ntfs': ('LocalNtfs', 'LocalPath'), 'smb': ('Smb', 'UncPath'),
                     'mapped_drive': ('Smb', 'MappedDrive')}
        if values.source_type not in providers or values.auth_mode != 'service_context' or values.secret_reference:
            raise NativeStorageError('Choose a local NTFS folder, SMB share, or mapped drive using the Native Agent account.', 422)
        location = values.source_location.strip()
        if values.source_type in {'local_ntfs', 'mapped_drive'} and re.fullmatch(r'[A-Za-z]:', location):
            location += '\\'
        if values.source_type in {'local_ntfs', 'mapped_drive'} and not re.match(r'^[A-Za-z]:[\\/]', location):
            raise NativeStorageError(
                'Enter a drive root such as D: or an absolute drive path such as D:\\Documents.', 422)
        provider, locator = providers[values.source_type]
        return dict(displayName=values.display_name, provider=provider, locatorKind=locator,
                    configuredPath=location, authenticationMode='ServiceContext')

    def get_source(self, source_id: str) -> dict:
        return self.source(self.request('GET', '/' + str(UUID(source_id))))

    def create_source(self, values) -> dict:
        body = self.settings(values)
        configuration = self.request('GET', '/configuration')
        if not isinstance(configuration, dict) or type(configuration.get('configurationRevision')) is not int:
            raise NativeStorageError('The Native Agent returned an incompatible configuration revision.')
        body['expectedConfigurationRevision'] = configuration['configurationRevision']
        return self.source(self.request('POST', body=body))

    def update_source(self, source_id: str, values) -> dict:
        body = self.settings(values)
        body.update(expectedSourceRevision=values.revision)
        return self.source(self.request('PATCH', '/' + str(UUID(source_id)), body))

    def action(self, source_id: str, action: str, revision: int) -> dict:
        source_id = str(UUID(source_id))
        if action not in {'probe', 'activate', 'deactivate', 'remove', 'reconnect'}:
            raise NativeStorageError('Unknown storage operation.', 422)
        if action == 'remove':
            from app.dataservices.storage_source_service import StorageSourceService, StorageSourceNotFoundError
            try:
                reference = StorageSourceService().get_source(source_id, require_active=False)
                if reference.watched_folder_count:
                    raise NativeStorageError('Remove this source\'s watched folders before removing the source.', 409)
            except StorageSourceNotFoundError:
                pass
            result = self.request('DELETE', f'/{source_id}?expectedRevision={revision}')
        else:
            result = self.request('POST', f'/{source_id}:{action}',
                                  None if action == 'probe' else {'expectedSourceRevision': revision})
        return self.source(result)

    def create_credential_authorization(self, source_id: str) -> dict:
        value = self.request('POST', '/' + str(UUID(source_id)) + ':credential-authorization')
        required = {'requestId', 'expiresAt', 'state', 'launchUri'}
        if not isinstance(value, dict) or not required.issubset(value) or value['state'] != 'pending':
            raise NativeStorageError('The Native Agent returned an invalid credential authorization.')
        return value

    def credential_authorization(self, request_id: str) -> dict:
        value = self.request('GET', '/credential-authorizations/' + str(UUID(request_id)))
        if not isinstance(value, dict) or value.get('state') not in {'pending', 'complete', 'cancelled', 'expired'}:
            raise NativeStorageError('The Native Agent returned an invalid credential authorization status.')
        return value
