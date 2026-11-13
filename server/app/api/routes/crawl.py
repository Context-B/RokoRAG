# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Depends
from uuid import UUID

from app.services.native_storage_service import NativeStorageService, NativeStorageError, native_storage_enabled
from app.services.console_storage_authorization import require_storage_administrator
from app.api.audited_admin_route import AuditedAdminRoute

from app.schemas.crawl import (
    AvailableFolderResponse,
    MountIdentityRequest,
    MountIdentityResponse,
    StorageSourceCreateRequest,
    StorageSourceActionRequest,
    StorageSourceUpdateRequest,
    StorageSourceResponse,
)
from app.dataservices.storage_source_service import (
    StorageSourceConflictError,
    StorageSourceInput,
    StorageSourceNotFoundError,
    StorageSourcePersistenceError,
    StorageSourceRecord,
    StorageSourceService,
    StorageSourceValidationError,
)
from app.dataservices.native_root_configuration_service import (
    DesiredNativeRoot,
    NativeRootConfigurationService,
)
from app.services.mount_identity_service import MountIdentityError, MountIdentityService
from app.services.native_file_service import NativeFileService, enroll_source_reference, source_path


def is_native_source(source_id):
    if not native_storage_enabled():
        return False
    try:
        NativeStorageService().get_source(str(source_id))
        return True
    except NativeStorageError as error:
        if error.status == 404:
            return False
        raise HTTPException(error.status, str(error)) from None


router = APIRouter(prefix="/crawl", tags=["crawl"], route_class=AuditedAdminRoute)
logger = logging.getLogger(__name__)


@router.get('/native-recovery')
def native_recovery_status():
    return native_call(lambda: NativeStorageService().recovery_status())


def _source_response(source: StorageSourceRecord) -> StorageSourceResponse:
    return StorageSourceResponse(
        source_id=source.source_id,
        display_name=source.display_name,
        source_type=source.source_type,
        source_location=source.source_location,
        watched_folder_count=source.watched_folder_count,
        health_status=source.health_status,
        health_message=source.health_message,
    )


def native_call(action):
    try:
        return action()
    except NativeStorageError as error:
        raise HTTPException(error.status, str(error)) from None


def _native_root_response(root: DesiredNativeRoot, observed: dict | None = None,
                          *, disconnected_message: str | None = None) -> StorageSourceResponse:
    lifecycle = 'Disconnected' if root.desired_active and observed is None else 'Inactive'
    health_status = 'disconnected' if lifecycle == 'Disconnected' else 'unavailable'
    if observed is not None:
        lifecycle = observed['lifecycle']
        health_status = observed['health_status']
    return StorageSourceResponse(
        source_id=root.source_id, display_name=root.display_name,
        source_type=root.source_type, source_location=root.source_location,
        watched_folder_count=root.watched_folder_count,
        health_status=health_status,
        health_message=(observed or {}).get('health_message') or disconnected_message,
        lifecycle=lifecycle, revision=root.revision, is_native=True,
        can_browse=bool(observed and observed['can_browse']),
        probe_message=(observed or {}).get('probe_message', ''),
        probe_succeeded=(observed or {}).get('probe_succeeded'),
        credentials_required=bool((observed or {}).get('credentials_required')),
    )


def _apply_native_roots() -> dict[str, dict]:
    result = NativeStorageService().ensure_hydrated()
    return {source['source_id']: source for source in
            (NativeStorageService.source(value) for value in result['sources'])}


def _native_display_name(value: str) -> str:
    name = value.strip()
    if not 1 <= len(name) <= 200:
        raise HTTPException(422, 'Enter a watched-root name between 1 and 200 characters.')
    return name


def _observe_native_roots() -> tuple[dict[str, dict], str | None]:
    try:
        return _apply_native_roots(), None
    except NativeStorageError:
        return {}, 'The Native Agent is unavailable. Restore it, then use Reconnect.'


@router.get('/storage-sources/capabilities')
def storage_capabilities():
    if native_storage_enabled():
        configuration = native_call(lambda: NativeStorageService().request('GET', '/configuration'))
        file_access_version = configuration.get('fileAccessVersion')
        return {'native': True, 'connected': True,
                'can_browse': isinstance(file_access_version, int) and file_access_version >= 1}
    return {'native': False, 'connected': False, 'can_browse': True}


@router.get('/storage-sources/{source_id}', response_model=StorageSourceResponse)
def native_storage_source(source_id: UUID):
    if not native_storage_enabled():
        raise HTTPException(409, 'Native Agent pairing is not configured.')
    try:
        root = NativeRootConfigurationService().get_root(source_id)
    except StorageSourceNotFoundError as error:
        raise HTTPException(404, str(error)) from error
    observed, error = _observe_native_roots()
    return _native_root_response(root, observed.get(str(source_id)), disconnected_message=error)


@router.patch('/storage-sources/{source_id}', response_model=StorageSourceResponse)
def update_native_storage_source(source_id: UUID, request: StorageSourceUpdateRequest):
    if not native_storage_enabled():
        raise HTTPException(409, 'Native Agent pairing is not configured.')
    native_settings = NativeStorageService.settings(request)
    try:
        root = NativeRootConfigurationService().update(
            source_id, expected_revision=request.revision,
            display_name=_native_display_name(request.display_name), source_type=request.source_type,
            source_location=str(native_settings['configuredPath']))
    except StorageSourceConflictError as error:
        raise HTTPException(409, str(error)) from error
    except StorageSourcePersistenceError as error:
        raise HTTPException(503, str(error)) from error
    observed, error = _observe_native_roots()
    return _native_root_response(root, observed.get(str(source_id)), disconnected_message=error)


@router.post('/storage-sources/{source_id}/actions/{action}', response_model=StorageSourceResponse)
def storage_action(source_id: UUID, action: str, request: StorageSourceActionRequest):
    if not native_storage_enabled():
        raise HTTPException(409, 'Native Agent pairing is not configured.')
    desired = NativeRootConfigurationService()
    try:
        root = desired.get_root(source_id)
    except StorageSourceNotFoundError:
        root = None
    if action == 'reconnect' and root is None:
        try:
            legacy = StorageSourceService().get_source(source_id, require_active=False)
            if request.revision != 0 or legacy.source_type != 'smb' or not legacy.is_active:
                raise StorageSourceConflictError(
                    'Only an active legacy SMB root can be reconnected through the Native Agent.')
            root = desired.promote_legacy_smb(source_id)
            observed, error = _observe_native_roots()
            result = observed.get(str(source_id))
            return _native_root_response(root, result, disconnected_message=error or
                'The Native Agent could not access this watched root. Check the share and reconnect.')
        except StorageSourceNotFoundError as error:
            raise HTTPException(404, str(error)) from error
        except StorageSourceConflictError as error:
            raise HTTPException(409, str(error)) from error
        except StorageSourcePersistenceError as error:
            raise HTTPException(503, str(error)) from error
    if action == 'remove' and root is None and not is_native_source(source_id):
        try:
            return _source_response(StorageSourceService().remove_source(source_id))
        except StorageSourceNotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except StorageSourceConflictError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except StorageSourcePersistenceError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
    if root is None:
        raise HTTPException(404, 'The watched root was not found.')
    try:
        if action == 'reconnect' and not getattr(request, 'credentials_authorized', False):
            observed, _ = _observe_native_roots()
            existing = observed.get(str(source_id))
            if existing and existing.get('credentials_required'):
                return _native_root_response(root, existing)
        if action == 'remove':
            desired.remove(source_id, expected_revision=request.revision)
            _observe_native_roots()
            return _native_root_response(root)
        if action in {'activate', 'deactivate', 'reconnect'}:
            already_desired = (action == 'activate' and root.desired_active) or (
                action == 'deactivate' and not root.desired_active)
            if not already_desired:
                root = desired.set_desired_active(
                    source_id, expected_revision=request.revision,
                    active=action != 'deactivate')
            observed, error = _observe_native_roots()
            result = observed.get(str(source_id))
            if result is None:
                return _native_root_response(root, disconnected_message=error or
                    'The Native Agent did not apply this watched root. Use Reconnect.')
            if already_desired:
                return _native_root_response(root, result)
        elif action == 'probe':
            native_call(_apply_native_roots)
            result = native_call(lambda: NativeStorageService().action(
                str(source_id), 'probe', request.revision))
        else:
            raise HTTPException(422, 'Unknown storage operation.')
    except StorageSourceConflictError as error:
        raise HTTPException(409, str(error)) from error
    except StorageSourcePersistenceError as error:
        raise HTTPException(503, str(error)) from error
    return _native_root_response(root, result)


@router.post('/storage-sources/{source_id}/credential-authorization')
def create_storage_credential_authorization(source_id: UUID) -> dict:
    return native_call(lambda: NativeStorageService().create_credential_authorization(str(source_id)))


@router.get('/storage-sources/credential-authorizations/{request_id}')
def storage_credential_authorization(request_id: UUID) -> dict:
    return native_call(lambda: NativeStorageService().credential_authorization(str(request_id)))


@router.get("/storage-sources", response_model=list[StorageSourceResponse])
def storage_sources() -> list[StorageSourceResponse]:
    responses = []
    desired_roots = NativeRootConfigurationService().list_roots() if native_storage_enabled() else ()
    if native_storage_enabled():
        observed, error = _observe_native_roots()
        responses.extend(_native_root_response(root, observed.get(str(root.source_id)),
                         disconnected_message=error) for root in desired_roots)
    for source in StorageSourceService().list_sources():
        if source.source_type == 'native_agent':
            continue
        if native_storage_enabled() and source.source_type != "local_bind":
            responses.append(StorageSourceResponse(
                source_id=source.source_id,
                display_name=source.display_name,
                source_type=source.source_type,
                source_location=source.source_location,
                watched_folder_count=source.watched_folder_count,
                health_status="disconnected",
                health_message=(
                    "This legacy source is not registered with the Native Agent. "
                    + ("Reconnect it to let the Native Agent test access, or remove it."
                       if source.source_type == 'smb' else
                       "Remove it or add the location again through a supported Native Agent.")
                ),
                lifecycle="Disconnected",
                can_browse=False,
            ))
            continue
        health_status = source.health_status
        health_message = source.health_message
        try:
            identity = MountIdentityService(source.runtime_path)
            identity.source_mount_identity()
            identity.list_available_folders()
            health_status = "healthy"
            health_message = None
        except MountIdentityError:
            health_status = "unavailable"
            health_message = "The source is not currently readable by RokoRAG."
        responses.append(StorageSourceResponse(
            source_id=source.source_id,
            display_name=source.display_name,
            source_type=source.source_type,
            source_location=source.source_location,
            watched_folder_count=source.watched_folder_count,
            health_status=health_status,
            health_message=health_message,
        ))
    return responses


@router.post(
    "/storage-sources",
    response_model=StorageSourceResponse,
    status_code=201,
)
def create_storage_source(
    request: StorageSourceCreateRequest,
) -> StorageSourceResponse:
    if native_storage_enabled():
        native_settings = NativeStorageService.settings(request)
        try:
            root = NativeRootConfigurationService().create(
                display_name=_native_display_name(request.display_name), source_type=request.source_type,
                source_location=str(native_settings['configuredPath']))
        except StorageSourceConflictError as error:
            raise HTTPException(409, str(error)) from error
        except StorageSourcePersistenceError as error:
            raise HTTPException(503, str(error)) from error
        observed, error = _observe_native_roots()
        return _native_root_response(root, observed.get(str(root.source_id)),
                                     disconnected_message=error)
    try:
        source = StorageSourceService().create_source(
            StorageSourceInput(
                display_name=request.display_name,
                source_type=request.source_type,
                source_location=request.source_location,
                auth_mode=request.auth_mode,
                secret_reference=request.secret_reference,
            )
        )
    except StorageSourceValidationError as error:
        raise HTTPException(
            status_code=422,
            detail={"message": str(error), "errors": error.errors},
        ) from error
    except StorageSourceConflictError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except StorageSourcePersistenceError as error:
        cause = type(error.__cause__).__name__ if error.__cause__ else "unknown"
        logger.error(
            "storage_source_create_failed source_type=%s database_error=%s",
            request.source_type,
            cause,
        )
        raise HTTPException(status_code=503, detail=str(error)) from error
    return _source_response(source)


@router.get(
    "/storage-sources/{source_id}/available-folders",
    response_model=list[AvailableFolderResponse],
)
def available_folders(
    source_id: str, parent: str = ""
) -> list[AvailableFolderResponse]:
    if is_native_source(source_id):
        listing = native_call(lambda: NativeFileService().children(source_id, parent or '.', folders_only=True))
        return [AvailableFolderResponse(relative_path=entry['relativePath']) for entry in listing['entries'] if entry['directory']]
    try:
        source = StorageSourceService().get_source(source_id)
        identity = MountIdentityService(source.runtime_path)
        identity.source_mount_identity()
        folders = identity.list_available_folders(parent)
    except StorageSourceNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except MountIdentityError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    return [AvailableFolderResponse(relative_path=path) for path in folders]


@router.post("/mount-identity", response_model=MountIdentityResponse)
def inspect_mount_identity(request: MountIdentityRequest) -> MountIdentityResponse:
    if is_native_source(request.source_id):
        result = native_call(lambda: NativeFileService().inspect(request.source_id, request.relative_path))
        enroll_source_reference(str(request.source_id))
        return MountIdentityResponse(relative_path=result['relativePath'],
            runtime_path=source_path(str(request.source_id), result['relativePath']),
            device_id=result['generation'], directory_id=result['identity'])
    try:
        source = StorageSourceService().get_source(request.source_id)
        service = MountIdentityService(source.runtime_path)
        service.source_mount_identity()
        identity = service.inspect(request.relative_path)
    except StorageSourceNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except MountIdentityError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return MountIdentityResponse(
        relative_path=identity.relative_path,
        runtime_path=identity.runtime_path,
        device_id=identity.device_id,
        directory_id=identity.directory_id,
    )
