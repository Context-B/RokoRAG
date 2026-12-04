"""Console client for indexing and storage operations on the RokoRAG backend.

Use IndexingService.from_environment() to construct the HTTP client. Storage
discovery may also revalidate the caller's Console session through OIDC and the DB.
"""
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC
from __future__ import annotations

import json
import re
import os
from dataclasses import dataclass
from http.client import RemoteDisconnected
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from urllib.parse import urlencode

from shared.console_request_context import console_storage_headers
from shared.permissions import INDEXING_ADMIN_ROLE
from console.services.oidc_auth_service import OidcAuthService, OidcAuthError


class IndexingServiceError(RuntimeError):
    """Raised when the console cannot start a RokoRAG operation."""


_OLD_NATIVE_READ_ERROR = (
    "The source is inactive, changed, or the path cannot be read. Check access and "
    "retry. Junctions and symbolic links are not supported."
)
_NATIVE_READ_ERROR = (
    "RokoRAG could not read this file from its watched root. Confirm that the root is "
    "Active, the file still exists at the displayed path, and the Native Agent account "
    "can read it; then run Sync again. Paths through junctions or symbolic links "
    "cannot be indexed."
)


def _display_failure_error(value: object) -> str:
    message = re.sub(r"^[A-Za-z_][A-Za-z0-9_.]*Error:\s*", "", str(value), count=1)
    return _NATIVE_READ_ERROR if message == _OLD_NATIVE_READ_ERROR else message


@dataclass(frozen=True, slots=True)
class IndexOperationResult:
    job_id: str
    workflow_id: str | None
    run_number: int
    mode: str
    status: str
    discovered: int
    queued: int
    completed: int
    indexed: int
    unchanged: int
    unsupported: int
    deleted: int
    failed: int
    error: str | None
    traversal_completed_at: str | None = None
    discovery_completed_at: str | None = None
    no_text: int = 0
    skipped: int = 0


@dataclass(frozen=True, slots=True)
class IndexFailure:
    item_id: int
    operation: str
    file_path: str
    disposition: str
    error: str


@dataclass(frozen=True, slots=True)
class IndexFailurePage:
    job_id: str
    total: int
    limit: int
    offset: int
    items: list[IndexFailure]


@dataclass(frozen=True, slots=True)
class MountIdentityResult:
    relative_path: str
    runtime_path: str
    device_id: str
    directory_id: str


@dataclass(frozen=True, slots=True)
class AvailableFolder:
    relative_path: str


@dataclass(frozen=True, slots=True)
class StorageSourceResult:
    source_id: str
    display_name: str
    source_type: str
    source_location: str | None
    watched_folder_count: int
    health_status: str
    health_message: str | None
    lifecycle: str | None = None
    revision: int = 0
    is_native: bool = False
    can_browse: bool = True
    probe_message: str = ''
    probe_succeeded: bool | None = None
    credentials_required: bool = False

    @property
    def type_label(self) -> str:
        return {
            "local_bind": "Host folder",
            "local_ntfs": "Native NTFS folder",
            "mapped_drive": "Native mapped drive",
            "smb": "Windows/SMB share",
            "nfs": "NFS export",
        }.get(self.source_type, "Storage source")


@dataclass(frozen=True, slots=True)
class StorageSourceInput:
    display_name: str = ""
    source_type: str = "smb"
    source_location: str = ""
    auth_mode: str = "password"
    secret_reference: str = ""


class IndexingService:
    def native_recovery_status(self) -> dict:
        return self._request('/crawl/native-recovery', 'Native configuration recovery', 'GET')

    def __init__(self, base_url: str, timeout_seconds: float = 3600) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds

    @classmethod
    def from_environment(cls) -> IndexingService:
        return cls(os.environ.get("ROKORAG_URL", "http://rokorag:8000"))

    def update_index(
        self, *, source_id: str = "", folder_id: str = ""
    ) -> IndexOperationResult:
        return self._job(
            self._post(
                "/indexing/update-index",
                "index update",
                self._scope_payload(source_id=source_id, folder_id=folder_id),
            )
        )

    def full_reindex(
        self, *, source_id: str = "", folder_id: str = ""
    ) -> IndexOperationResult:
        return self._job(
            self._post(
                "/indexing/reindex/full",
                "forced full re-index",
                self._scope_payload(source_id=source_id, folder_id=folder_id),
            )
        )

    @staticmethod
    def _scope_payload(*, source_id: str, folder_id: str) -> dict[str, object]:
        payload: dict[str, object] = {}
        if source_id:
            payload["source_id"] = source_id
        if folder_id:
            payload["folder_id"] = folder_id
        return payload

    def inspect_mount(self, source_id: str, relative_path: str) -> MountIdentityResult:
        payload = self._post(
            "/crawl/mount-identity",
            "watched-folder identity inspection",
            {"source_id": source_id, "relative_path": relative_path},
        )
        try:
            return MountIdentityResult(
                relative_path=str(payload["relative_path"]),
                runtime_path=str(payload["runtime_path"]),
                device_id=str(payload["device_id"]),
                directory_id=str(payload["directory_id"]),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise IndexingServiceError(
                "RokoRAG returned an invalid watched-folder identity."
            ) from error

    def available_folders(
        self, source_id: str, parent_path: str = ""
    ) -> tuple[AvailableFolder, ...]:
        query = urlencode({"parent": parent_path}) if parent_path else ""
        payload = self._request(
            f"/crawl/storage-sources/{source_id}/available-folders"
            f"{f'?{query}' if query else ''}",
            "available source folders",
            "GET",
            allow_list=True,
        )
        try:
            return tuple(
                AvailableFolder(relative_path=str(item["relative_path"]))
                for item in payload
                if isinstance(item, dict)
            )
        except (KeyError, TypeError, ValueError) as error:
            raise IndexingServiceError(
                "RokoRAG returned an invalid available-folder list."
            ) from error

    def storage_sources(self) -> tuple[StorageSourceResult, ...]:
        """List sources for this caller, retaining backend authorization on every read."""
        payload = self._request(
            "/crawl/storage-sources",
            "storage sources",
            "GET",
            allow_list=True,
        )
        try:
            return tuple(
                StorageSourceResult(
                    source_id=str(item["source_id"]),
                    display_name=str(item["display_name"]),
                    source_type=str(item["source_type"]),
                    source_location=(
                        str(item["source_location"])
                        if item.get("source_location")
                        else None
                    ),
                    watched_folder_count=int(item.get("watched_folder_count", 0)),
                    health_status=str(item["health_status"]),
                    lifecycle=item.get('lifecycle'), revision=int(item.get('revision', 0)),
                    is_native=bool(item.get('is_native', False)), can_browse=bool(item.get('can_browse', True)),
                    health_message=(
                        str(item["health_message"])
                        if item.get("health_message")
                        else None
                    ),
                    credentials_required=bool(item.get('credentials_required', False)),
                )
                for item in payload
                if isinstance(item, dict)
            )
        except (KeyError, TypeError, ValueError) as error:
            raise IndexingServiceError(
                "RokoRAG returned an invalid storage-source list."
            ) from error

    def storage_capabilities(self) -> dict:
        return self._request('/crawl/storage-sources/capabilities', 'Native Agent connection', 'GET')

    def native_storage_source(self, source_id: str) -> dict:
        from uuid import UUID
        return self._request('/crawl/storage-sources/' + str(UUID(source_id)), 'source settings', 'GET')

    def update_storage_source(self, source_id: str, values: StorageSourceInput, revision: int) -> dict:
        from uuid import UUID
        return self._request('/crawl/storage-sources/' + str(UUID(source_id)), 'source update', 'PATCH',
            dict(display_name=values.display_name, source_type=values.source_type,
                 source_location=values.source_location, auth_mode=values.auth_mode,
                 secret_reference=values.secret_reference or None, revision=revision))

    def storage_action(self, source_id: str, action: str, revision: int,
                       credentials_authorized: bool = False) -> dict:
        from uuid import UUID
        source_id = str(UUID(source_id))
        if action not in {'probe', 'activate', 'deactivate', 'remove', 'reconnect'}:
            raise IndexingServiceError('Unknown source operation.')
        return self._post(f'/crawl/storage-sources/{source_id}/actions/{action}', 'source ' + action,
                          {'revision': revision, 'credentials_authorized': credentials_authorized})

    def create_credential_authorization(self, source_id: str) -> dict:
        from uuid import UUID
        return self._post('/crawl/storage-sources/' + str(UUID(source_id)) + '/credential-authorization',
                          'credential authorization', {})

    def credential_authorization(self, request_id: str) -> dict:
        from uuid import UUID
        return self._request('/crawl/storage-sources/credential-authorizations/' + str(UUID(request_id)),
                             'credential authorization status', 'GET')

    def create_storage_source(
        self, values: StorageSourceInput
    ) -> StorageSourceResult:
        payload = self._post(
            "/crawl/storage-sources",
            "watched-root creation",
            {
                "display_name": values.display_name,
                "source_type": values.source_type,
                "source_location": values.source_location,
                "auth_mode": values.auth_mode,
                "secret_reference": values.secret_reference or None,
            },
        )
        try:
            return StorageSourceResult(
                source_id=str(payload["source_id"]),
                display_name=str(payload["display_name"]),
                source_type=str(payload["source_type"]),
                source_location=str(payload["source_location"]),
                watched_folder_count=int(payload.get("watched_folder_count", 0)),
                health_status=str(payload["health_status"]),
                health_message=(
                    str(payload["health_message"])
                    if payload.get("health_message")
                    else None
                ),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise IndexingServiceError(
                "RokoRAG returned an invalid watched-root result."
            ) from error

    def get_job(self, job_id: str) -> IndexOperationResult:
        return self._job(self._request(f"/indexing/jobs/{job_id}", "index job", "GET"))

    def latest_job(self) -> IndexOperationResult | None:
        payload = self._request(
            "/indexing/jobs/latest",
            "latest index job",
            "GET",
            allow_null=True,
        )
        return self._job(payload) if payload else None

    def cancel_job(self, job_id: str) -> IndexOperationResult:
        return self._job(
            self._post(f"/indexing/jobs/{job_id}/cancel", "index cancellation")
        )

    def resume_job(self, job_id: str) -> IndexOperationResult:
        return self._job(self._post(f"/indexing/jobs/{job_id}/resume", "index resume"))

    def get_failures(
        self,
        job_id: str,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> IndexFailurePage:
        payload = self._request(
            f"/indexing/jobs/{job_id}/failures?limit={limit}&offset={offset}",
            "index job failures",
            "GET",
        )
        try:
            raw_items = payload.get("items", [])
            if not isinstance(raw_items, list):
                raise TypeError("items is not a list")
            return IndexFailurePage(
                job_id=str(payload["job_id"]),
                total=int(payload["total"]),
                limit=int(payload["limit"]),
                offset=int(payload["offset"]),
                items=[
                    IndexFailure(
                        item_id=int(item["item_id"]),
                        operation=str(item["operation"]),
                        file_path=str(item["file_path"]),
                        disposition=str(item.get("disposition") or "failed"),
                        error=_display_failure_error(item["error"]),
                    )
                    for item in raw_items
                    if isinstance(item, dict)
                ],
            )
        except (KeyError, TypeError, ValueError) as error:
            raise IndexingServiceError(
                "RokoRAG returned invalid index-failure details."
            ) from error

    @staticmethod
    def _job(payload: dict[str, object]) -> IndexOperationResult:
        try:
            return IndexOperationResult(
                job_id=str(payload["job_id"]),
                workflow_id=str(payload["workflow_id"]) if payload.get("workflow_id") else None,
                run_number=int(payload["run_number"]),
                mode=str(payload["mode"]),
                status=str(payload["status"]),
                discovered=int(payload.get("discovered", 0)),
                queued=int(payload.get("queued", 0)),
                completed=int(payload.get("completed", 0)),
                indexed=int(payload.get("indexed", 0)),
                unchanged=int(payload.get("unchanged", 0)),
                no_text=int(payload.get("no_text", 0)),
                skipped=int(payload.get("skipped", 0)),
                unsupported=int(payload.get("unsupported", 0)),
                deleted=int(payload.get("deleted", 0)),
                failed=int(payload.get("failed", 0)),
                error=str(payload["error"]) if payload.get("error") else None,
                traversal_completed_at=payload.get("traversal_completed_at"),
                discovery_completed_at=payload.get("discovery_completed_at"),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise IndexingServiceError("RokoRAG returned an invalid index-job result.") from error

    def _post(
        self,
        path: str,
        operation_name: str,
        payload: dict[str, object] | None = None,
    ) -> dict[str, object]:
        return self._request(path, operation_name, "POST", payload)

    def activity_progress(self):
        return self._request('/indexing/activity-progress', 'live indexing progress', 'GET')['items']

    def overview(self):
        return self._request("/indexing/overview", "indexing overview", "GET")

    def clear_completed_counters(self):
        return self._post("/indexing/clear-completed-counters", "clear completed counters")

    def retry_incomplete(self, folder_id):
        return self._post('/indexing/update-index','retry failed/partial files',
                          {'folder_id':str(folder_id),'retry_incomplete':True})

    def sync_schedule(self, folder_id, payload=None, *, delete=False):
        return self._request(f'/indexing/folders/{folder_id}/schedule', 'Sync schedule',
                             'DELETE' if delete else 'POST' if payload is not None else 'GET', payload)

    def preview_sync_schedule(self, payload):
        return self._post('/indexing/schedules/preview', 'schedule preview', payload)

    def queue_status(self):
        return self._request(
            "/indexing/queue-status",
            "task queues",
            "GET",
        )["items"]

    def docling_ocr(self) -> dict[str, object]:
        return self._request('/indexing/docling/ocr', 'Docling OCR setting', 'GET')

    def verify_pipeline(self):
        """Return the route, model and dimensions verified by the backend's first-run fixture."""
        return self._post('/indexing/docling/verify-pipeline', 'pipeline verification', {})

    def start_first_index(self, folder_id, job_id):
        """Return the durable full job for this wizard reservation, including after a lost reply."""
        return self._job(self._post(f'/indexing/first-index/{folder_id}/{job_id}', 'first full index', {}))

    def save_docling_ocr(self, enabled: bool) -> dict[str, object]:
        return self._request('/indexing/docling/ocr', 'Docling OCR setting', 'PUT',
                             {'enabled': enabled})

    def docling_enrichments(self) -> dict[str, object]:
        return self._request('/indexing/docling/enrichments', 'Docling enrichments', 'GET')

    def docling_model_status(self):
        return self._request('/indexing/docling/model-status', 'Docling model status', 'GET')

    def save_docling_enrichments(self, choices: dict[str, bool]) -> dict[str, object]:
        return self._request('/indexing/docling/enrichments', 'Docling enrichments', 'PUT', choices)

    def docling_parsing_options(self) -> dict[str, object]:
        return self._request('/indexing/docling/parsing-options', 'Docling parsing options', 'GET')

    def save_docling_parsing_options(self, ocr_enabled: bool,
                                     choices: dict[str, bool] | None,
                                     timeout_seconds: int, audio_enabled: bool | None = None) -> dict[str, object]:
        """Save parsing preferences through the API, preserving omitted optional choices."""
        payload: dict[str, object] = {'ocr_enabled': ocr_enabled, 'timeout_seconds': timeout_seconds}
        if audio_enabled is not None:
            payload['audio_enabled'] = audio_enabled
        if choices is not None:
            payload['choices'] = choices
        return self._request('/indexing/docling/parsing-options', 'Docling parsing options', 'PUT', payload)

    def _request(
        self,
        path: str,
        operation_name: str,
        method: str,
        request_payload: dict[str, object] | None = None,
        *,
        allow_null: bool = False,
        allow_list: bool = False,
    ) -> dict[str, object] | list[object]:
        request = Request(
            f"{self.base_url}{path}",
            data=(
                json.dumps(request_payload or {}).encode("utf-8")
                if method in {"POST", "PATCH", "PUT"}
                else None
            ),
            method=method,
            headers={"Content-Type": "application/json", "Accept": "application/json",
                     **(console_storage_headers.get() if path.startswith(("/crawl/", "/indexing/")) else {})},
        )
        try:
            try:
                response = urlopen(request, timeout=self.timeout_seconds)
            except HTTPError as denied:
                session = request.get_header("X-rokorag-console-session")
                if denied.code != 403 or method != "GET" or path != "/crawl/storage-sources" or not session:
                    raise
                # The authorization window can expire between Console admission
                # and the source lookup, especially while recording the folder audit.
                try:
                    principal = OidcAuthService.from_environment().authenticate(session)
                except OidcAuthError as error:
                    denied.close()
                    raise IndexingServiceError("Could not verify the Console session. Sign in again and retry.") from error
                if principal is None or INDEXING_ADMIN_ROLE not in principal.roles:
                    raise
                denied.close()
                response = urlopen(request, timeout=self.timeout_seconds)
            with response as stream:
                payload = json.loads(stream.read().decode("utf-8"))
        except HTTPError as error:
            detail = _error_detail(error)
            raise IndexingServiceError(f"RokoRAG rejected the {operation_name} request: {detail}") from error
        except (URLError, RemoteDisconnected, TimeoutError, json.JSONDecodeError) as error:
            raise IndexingServiceError(f"Unable to reach RokoRAG at {self.base_url}.") from error
        if payload is None and allow_null:
            return {}
        if allow_list and isinstance(payload, list):
            return payload
        if not isinstance(payload, dict):
            raise IndexingServiceError(f"RokoRAG returned an invalid {operation_name} result.")
        return payload


def _error_detail(error: HTTPError) -> str:
    body = error.read().decode("utf-8", errors="replace")
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return f"HTTP {error.code}"
    if isinstance(payload, dict):
        detail = payload.get("detail")
        if isinstance(detail, str):
            return detail
        if isinstance(detail, dict) and isinstance(detail.get("message"), str):
            field_errors = detail.get("errors")
            if isinstance(field_errors, dict):
                messages = [str(value) for value in field_errors.values() if value]
                if messages:
                    return f"{detail['message']} {' '.join(messages)}"
            return str(detail["message"])
    return f"HTTP {error.code}"
