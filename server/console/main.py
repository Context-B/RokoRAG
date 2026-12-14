"""Serve the administrative Console through the FastAPI app.

The app authenticates browser requests, renders administration and first-run
pages, and delegates database, identity, storage and indexing operations.
"""
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import os
import logging
import asyncio
import psycopg
from shared.audit_context import AuditContext
from shared.audit_operations import record as record_audit, call as audit_call
from shared.native_audit import NativeAuditError
from uuid import uuid4
from shared.embedding_defaults import default_embedding_batch_size
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

from console.services.file_type_service import supported_include_patterns
from console.services.windows_export_service import windows_runtime
from shared.console_request_context import console_storage_headers

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from console.services.embedding_profile_service import (
    CloudEmbeddingSelection,
    EmbeddingProfileError,
    EmbeddingProfileService,
    LocalEmbeddingSelection,
)
from console.services.fastembed_model_service import FastEmbedModelError, FastEmbedModelService
from console.services.index_checker_service import IndexCheckerError, IndexCheckerService
from console.services.bifrost_model_service import (
    BifrostModel,
    BifrostModelError,
    BifrostModelInput,
    BifrostModelService,
)
from console.services.navigation_service import NavigationService
from console.services.setup_checklist_service import SetupChecklistError, SetupChecklistService
from console.services.bifrost_navigation_service import open_bifrost
from console.services.native_agent_diagnostics_service import (
    NativeAgentDiagnosticsService,
)
from console.services.indexing_service import (
    IndexingService,
    IndexingServiceError,
    StorageSourceInput,
)
from app.services.embedding_rebuild_service import EmbeddingRebuildError, EmbeddingRebuildService
from console.indexing_readiness import indexing_blockers
from console.parsing_resources import parsing_resources
from console.services.identity_bootstrap_service import (
    IdentityBootstrapError,
    IdentityBootstrapService,
)
from console.services.oidc_auth_service import OidcAuthError, OidcAuthService
from console.personal_login import router as personal_login_router
from console.services.watched_folder_service import (
    WatchedFolder,
    WatchedFolderError,
    WatchedFolderInput,
    WatchedFolderService,
)


from console.model_sources import router as model_sources_router
from console import index_diagnostics
from console.chat_clients import router as chat_clients_router

app = FastAPI(title="RokoRAG Console")

@app.exception_handler(NativeAuditError)
async def audit_failure(request: Request, error: NativeAuditError):
    return PlainTextResponse(str(error), status_code=503,
                             headers={'Cache-Control': 'no-store', 'X-RokoRAG-Audit-Error': 'true'})
from console.backups import router as backups_router
app.include_router(backups_router)
app.include_router(personal_login_router)
app.include_router(model_sources_router)
from console.local_claude import router as local_claude_router
app.include_router(local_claude_router)
app.include_router(chat_clients_router)
app.include_router(index_diagnostics.router)
from console.direct_mcp import router as direct_mcp_router
app.include_router(direct_mcp_router)
from console.ingress import router as ingress_router
app.include_router(ingress_router)
from console.search_indexes import router as search_indexes_router
app.include_router(search_indexes_router)
from console import first_index
from console.services.first_index_state import PIPELINE, gated_path, read_state
app.include_router(first_index.router)
templates = Jinja2Templates(directory="console/templates")
templates.env.globals["supported_include_patterns"] = supported_include_patterns
class ConsoleStaticFiles(StaticFiles):
    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if path in {'chat_wizard.js', 'local_claude.js', 'location-connectivity.js'}:
            response.headers['Cache-Control'] = 'no-cache'
        return response


app.mount("/static", ConsoleStaticFiles(directory="console/static"), name="static")


def model_service() -> BifrostModelService:
    return BifrostModelService.from_environment()


def embedding_profile_service(request=None) -> EmbeddingProfileService:
    return EmbeddingProfileService.from_environment(audit_context=getattr(request.state, 'audit_context', None) if request else None)


def pending_embedding_rebuild() -> bool:
    try:
        job = EmbeddingRebuildService(os.environ.get('DATABASE_URL')).latest()
        return bool(job and not job.get('activated') and job['status'] in {'queued', 'running', 'failed', 'paused', 'review'})
    except Exception:
        return False


def indexing_service() -> IndexingService:
    return IndexingService.from_environment()


def index_checker_service() -> IndexCheckerService:
    return IndexCheckerService.from_environment()


def fastembed_model_service() -> FastEmbedModelService:
    return FastEmbedModelService.from_environment()


def identity_bootstrap_service() -> IdentityBootstrapService:
    return IdentityBootstrapService.from_environment()


def oidc_auth_service() -> OidcAuthService:
    return OidcAuthService.from_environment()


def watched_folder_service() -> WatchedFolderService:
    return WatchedFolderService.from_environment()


def native_agent_diagnostics_service() -> NativeAgentDiagnosticsService:
    return NativeAgentDiagnosticsService.from_environment()


def setup_checklist_service() -> SetupChecklistService:
    return SetupChecklistService.from_environment()


def console_public_url() -> str:
    from shared.public_urls import from_environment
    return from_environment("CONSOLE_PUBLIC_URL")


def setup_response(
    request: Request,
    *,
    error: str = "",
    selected_mode: str = "",
) -> HTMLResponse:
    try:
        service = identity_bootstrap_service()
        state = service.get_state()
    except IdentityBootstrapError as exc:
        state = None
        error = error or str(exc)
    return templates.TemplateResponse(
        request=request,
        name="setup/identity.html",
        context={
            "state": state,
            "error": error,
            "selected_mode": selected_mode,
            "development": os.environ.get("APP_ENV", "development").lower()
            in {"development", "dev", "test"},
        },
    )


def embedding_models() -> list[BifrostModel]:
    return [
        model
        for model in model_service().list_models()
        if model.is_active and model.mode == "embedding"
    ]


def model_input(form: Mapping[str, Any]) -> BifrostModelInput:
    return BifrostModelInput(
        model_name=str(form.get("provider_model_name") or "").strip(),
        source_id=str(form.get("source_id") or ""),
        provider_model_name=str(form.get("provider_model_name") or ""),
        is_active=form.get("is_active") == "on",
    )


def watched_folder_input(form: Mapping[str, Any]) -> WatchedFolderInput:
    return WatchedFolderInput(
        source_id=str(form.get("source_id") or ""),
        folder_path=str(form.get("folder_path") or ""),
        include_patterns=str(form.get("include_patterns") or ""),
        exclude_patterns=str(form.get("exclude_patterns") or ""),
        is_active=form.get("is_active") == "on",
        sync_retry_policy=str(form.get("sync_retry_policy") or "every"),
        sync_retry_hours=form.get("sync_retry_hours") or 24,
    )


def storage_source_input(form: Mapping[str, Any]) -> StorageSourceInput:
    return StorageSourceInput(
        display_name=str(form.get("display_name") or ""),
        source_type=str(form.get("source_type") or "smb"),
        source_location=str(form.get("source_location") or ""),
        auth_mode=str(form.get("auth_mode") or ""),
        secret_reference=str(form.get("secret_reference") or ""),
    )


def require_native_storage() -> None:
    capabilities = indexing_service().storage_capabilities()
    if not capabilities.get('native') or not capabilities.get('connected'):
        raise IndexingServiceError('Native Agent pairing is incomplete. Complete deployment pairing before adding locations.')


def storage_source_dialog_response(
    request: Request,
    *,
    source_id: str = "",
    revision: int = 0,
    values: StorageSourceInput | None = None,
    error: str = "",
) -> HTMLResponse:
    try:
        require_native_storage()
        storage_available = True
    except IndexingServiceError as exc:
        storage_available = False
        error = error or str(exc)
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/add_storage_source_dialog.html",
        context={
            "values": values or StorageSourceInput(source_type='local_ntfs', auth_mode='service_context'),
            "error": error,
            "storage_available": storage_available,
            "source_id": source_id,
            "revision": revision,
        },
    )


def watched_folder_form_response(
    request: Request,
    *,
    values: WatchedFolder | WatchedFolderInput | None = None,
    folder_id: str = "",
    errors: dict[str, str] | None = None,
    message: str = "",
    deleted: bool = False,
) -> HTMLResponse:
    guidance = watched_folder_guidance(values.source_id if values else "")
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/watched_folder_form.html",
        context={
            "values": values,
            "folder_id": folder_id,
            "errors": errors or {},
            "message": message,
            "deleted": deleted,
            **guidance,
        },
    )


def watched_folder_dialog_response(
    request: Request,
    *,
    values: WatchedFolderInput,
    errors: dict[str, str] | None = None,
) -> HTMLResponse:
    guidance = watched_folder_guidance(values.source_id)
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/add_watched_folder_dialog.html",
        context={
            "values": values,
            "errors": errors or {},
            **guidance,
        },
    )


def watched_folder_guidance(selected_source_id: str = "") -> dict[str, object]:
    service = watched_folder_service()
    try:
        sources = service.storage_sources()
    except WatchedFolderError as exc:
        return {
            "sources": (),
            "selected_source": None,
            "available_folders": (),
            "discovery_error": str(exc),
            "source_root": service.source_root_label,
        }
    selected = next(
        (source for source in sources if source.source_id == selected_source_id),
        sources[0] if sources else None,
    )
    try:
        folders = (
            service.available_source_folders(selected.source_id) if selected and selected.can_browse and selected.health_status == "healthy" else ()
        )
        discovery_error = ""
    except WatchedFolderError as exc:
        folders = ()
        discovery_error = str(exc)
    return {
        "sources": sources,
        "selected_source": selected,
        "available_folders": folders,
        "discovery_error": discovery_error,
        "source_root": service.source_root_label,
    }


def model_form_response(
    request: Request,
    *,
    model: BifrostModel | BifrostModelInput | None = None,
    model_id: str = "",
    errors: dict[str, str] | None = None,
    message: str = "",
    deleted: bool = False,
) -> HTMLResponse:
    from shared.model_sources import ModelSourceError
    try:
        sources = model_service().store.list_sources()
    except ModelSourceError as exc:
        sources = []
        errors = {**(errors or {}), "form": str(exc)}
    response = templates.TemplateResponse(
        request=request,
        name="admin/partials/model_form.html",
        context={
            "model": model,
            "model_id": model_id,
            "errors": errors or {},
            "message": message,
            "deleted": deleted,
            "sources": sources,
        },
    )

    response.headers["HX-Trigger"] = "modelsChanged"
    return response


def embedding_config_response(
    request: Request,
    *,
    selection: CloudEmbeddingSelection | None = None,
    local_selection: LocalEmbeddingSelection | None = None,
    error: str = "",
    message: str = "",
    displayed_route: str = "",
    pending_change: dict[str, object] | None = None,
    count_inputs: dict[str, str] | None = None,
) -> HTMLResponse:
    try:
        rebuild_job = EmbeddingRebuildService(os.environ.get('DATABASE_URL'), audit_context=request.state.audit_context).latest()
    except Exception:
        rebuild_job = None
    try:
        models = embedding_models()
    except BifrostModelError as exc:
        models = []
        error = error or str(exc)

    local_device = None
    try:
        local_service = fastembed_model_service()
        local_models = local_service.list_models()
    except FastEmbedModelError as exc:
        local_models = []
        error = error or str(exc)
    else:
        try:
            local_device = local_service.runtime_device()
        except FastEmbedModelError:
            pass

    try:
        profiles = embedding_profile_service(request)
        saved_selection = profiles.get_cloud_selection()
        saved_local_selection = profiles.get_local_selection()
        active_route = profiles.get_active_route()
    except EmbeddingProfileError as exc:
        saved_selection = None
        saved_local_selection = None
        active_route = None
        error = error or str(exc)

    chosen_selection = saved_selection
    chosen_local_selection = saved_local_selection
    chosen_route = active_route
    has_pending_rebuild = bool(rebuild_job and not rebuild_job.get('activated') and rebuild_job['status'] in {'queued', 'running', 'failed', 'paused', 'review'})
    rebuild_state_description = ''
    if has_pending_rebuild:
        rebuild_state_description = {
            'queued': 'queued', 'running': 'currently underway',
            'failed': 'paused', 'paused': 'paused', 'review': 'awaiting review',
        }[rebuild_job['status']]
    if has_pending_rebuild:
        target = rebuild_job['target_profile']
        chosen_route = target['route_type']
        batch_size = target.get('embedding_batch_size', default_embedding_batch_size(chosen_route))
        if chosen_route == 'cloud_bifrost':
            chosen_selection = CloudEmbeddingSelection(
                target['model_reference'], '', target['vector_dimensions'], batch_size, target.get('chunk_chars'), target.get('chunk_target_tokens', 400))
        else:
            chosen_local_selection = LocalEmbeddingSelection(
                target['model_reference'], target['vector_dimensions'], batch_size, target.get('chunk_target_tokens', 400))
    # A submitted edit takes precedence; otherwise show the user's durable choice,
    # including a rebuild target that has not yet become searchable.
    selection = selection or chosen_selection
    local_selection = local_selection or chosen_local_selection

    cloud_selection_warning = ""
    if selection:
        selected_model = next((model for model in models if model.model_id == selection.model_id), None)
        if selected_model:
            selection.model_name = selected_model.model_name
        else:
            cloud_selection_warning = "The saved cloud selection is unavailable or is not an active embedding model. Select a different cloud model or clear the saved selection below."

    displayed_route = (displayed_route or chosen_route
                       or ("cloud_bifrost" if models else "local_fastembed"))
    displayed_selection = selection if displayed_route == "cloud_bifrost" else local_selection
    from shared.cloud_embedding_policy import cloud_preparation, fixed_embedding_dimensions
    from shared.embedding_policy import EmbeddingPolicyError
    automatic_chunking = {}
    model_token_limits = {}
    model_dimensions = {}
    for model in models:
        model_reference = str(model.bifrost_params.get('model') or f'{model.provider}/{model.provider_model_name}')
        model_dimensions[model.model_id] = fixed_embedding_dimensions(model_reference) or model.output_vector_size
        try:
            preparation = cloud_preparation(model_reference)
            automatic_chunking[model.model_id] = preparation.policy.backend != 'unverified-cloud'
            if preparation.policy.backend not in {'unverified-cloud', 'manual-cloud'}:
                model_token_limits[model.model_id] = preparation.policy.max_tokens
        except EmbeddingPolicyError:
            automatic_chunking[model.model_id] = False
    default_dimensions = selection.vector_dimensions if selection else (
        model_dimensions.get(models[0].model_id) if models else None)

    def profile_label(route, reference, dimensions):
        if route == 'cloud_bifrost':
            model = next((model for model in models if model.model_id == reference), None)
            name = f'{model.provider}/{model.provider_model_name}' if model else reference
        else:
            name = reference
        return f'{name} - {dimensions} dimensions'

    rebuild_target_label = ''
    if rebuild_job and rebuild_job['status'] in {'queued', 'running', 'failed', 'paused', 'review'}:
        target = rebuild_job['target_profile']
        rebuild_target_label = profile_label(target['route_type'], target['model_reference'], target['vector_dimensions'])
    lifecycle = index_lifecycle_context(pending_change)
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/embedding_config.html",
        context={
            "embedding_memory_warning": os.getenv("ROKORAG_EMBEDDING_MEMORY_WARNING"),
            "embedding_memory_guidance": os.getenv("ROKORAG_EMBEDDING_MEMORY_GUIDANCE"),
            "models": models,
            "automatic_chunking": automatic_chunking,
            "model_token_limits": model_token_limits,
            "model_dimensions": model_dimensions,
            "rebuild_target_label": rebuild_target_label,
            "selection": selection,
            "local_selection": local_selection,
            "saved_selection": saved_selection,
            "saved_local_selection": saved_local_selection,
            "chosen_selection": chosen_selection,
            "chosen_local_selection": chosen_local_selection,
            "chosen_route": chosen_route,
            "has_pending_rebuild": has_pending_rebuild,
            "rebuild_state_description": rebuild_state_description,
            "active_route": active_route,
            "displayed_route": displayed_route,
            "local_models": local_models,
            "downloaded_local_models": [model for model in local_models if model.downloaded],
            "available_local_models": [model for model in local_models if not model.downloaded],
            "local_device": local_device,
            "vector_dimensions": default_dimensions or '',
            "chunk_target_tokens": getattr(displayed_selection, 'chunk_target_tokens', 400),
            "local_batch_default": default_embedding_batch_size("local_fastembed"),
            "cloud_batch_default": default_embedding_batch_size("cloud_bifrost"),
            "embedding_batch_size": (getattr(displayed_selection, 'embedding_batch_size',
                                              default_embedding_batch_size(displayed_route))
                                     if displayed_selection else default_embedding_batch_size(displayed_route)),
            "error": error,
            "message": message,
            "pending_change": pending_change,
            "rebuild_job": rebuild_job,
            "cloud_selection_warning": cloud_selection_warning,
            "lifecycle": lifecycle,
            **(count_inputs or {}),
        },
    )


def embedding_selection_changed(
    profiles: EmbeddingProfileService,
    *,
    route_type: str,
    model_reference: str,
    vector_dimensions: int,
    chunk_chars: int | None = None,
    chunk_target_tokens: int = 400,
) -> bool:
    if profiles.get_active_route() != route_type:
        return True
    if route_type == "cloud_bifrost":
        current = profiles.get_cloud_selection()
        return current is None or (
            current.model_id != model_reference
            or current.vector_dimensions != vector_dimensions
            or current.chunk_chars != chunk_chars
            or current.chunk_target_tokens != chunk_target_tokens
        )
    current = profiles.get_local_selection()
    return current is None or (
        current.model_name != model_reference
        or current.vector_dimensions != vector_dimensions
        or current.chunk_target_tokens != chunk_target_tokens
    )


def fastembed_model_list_response(
    request: Request,
    *,
    message: str = "",
    error: str = "",
) -> HTMLResponse:
    try:
        models = [
            model for model in fastembed_model_service().list_models() if model.downloaded
        ]
        profiles = embedding_profile_service(request)
        usage_by_model = {
            model.model_name: profiles.get_fastembed_usage(model.model_name)
            for model in models
        }
    except (FastEmbedModelError, EmbeddingProfileError) as exc:
        models = []
        usage_by_model = {}
        error = error or str(exc)

    return templates.TemplateResponse(
        request=request,
        name="admin/partials/fastembed_model_list.html",
        context={
            "models": models,
            "usage_by_model": usage_by_model,
            "message": message,
            "error": error,
        },
    )


def fastembed_download_form_response(
    request: Request,
    *,
    message: str = "",
    error: str = "",
    completed: bool = False,
) -> HTMLResponse:
    try:
        models = [
            model
            for model in fastembed_model_service().list_models()
            if not model.downloaded
        ]
    except FastEmbedModelError as exc:
        models = []
        error = error or str(exc)

    return templates.TemplateResponse(
        request=request,
        name="admin/partials/fastembed_download_form.html",
        context={
            "models": models,
            "message": message,
            "error": error,
            "completed": completed,
        },
    )


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.middleware('http')
async def storage_request_identity(request: Request, call_next: Any) -> Any:
    token = console_storage_headers.set({
        'X-RokoRAG-Console-Session': request.cookies.get('rokorag_console_session', ''),
        'X-RokoRAG-Console-CSRF': request.headers.get('x-csrf-token', ''),
        'X-RokoRAG-Operation': getattr(getattr(request.state, 'audit_context', None), 'operation_id', ''),
    })
    try:
        return await call_next(request)
    finally:
        console_storage_headers.reset(token)


from shared.permissions import console_access_allowed, console_route_roles
from console.services.oidc_auth_service import OidcUnavailableError


@app.middleware("http")
async def require_identity_setup(request: Request, call_next: Any) -> Any:
    request.state.wslc_help = os.environ.get("ROKORAG_WSLC_HELP") == "1"
    request.state.principal = None
    request.state.csrf_token = ""
    path = request.url.path
    # Browsers fetch this automatically during login. Starting another OIDC transaction
    # for the icon can replace the pending login cookie and save the icon as its destination.
    if path == "/favicon.ico" and request.method in {"GET", "HEAD"}:
        return PlainTextResponse(status_code=204)
    if path.startswith('/internal/tool-auth/'):
        return await asyncio.to_thread(authorize_tool, request, path.rsplit('/', 1)[-1])
    if path == '/internal/backups-auth':
        from console.backups import authorize
        return authorize(request)
    if path == "/health" or path.startswith(("/setup", "/static", "/personal/")):
        return await call_next(request)
    try:
        state = identity_bootstrap_service().get_state()
    except IdentityBootstrapError:
        return RedirectResponse("/setup", status_code=303)
    if state.setup_required:
        if state.status == "awaiting_login_verification" and path in {
            "/auth/login",
            "/auth/callback",
        }:
            return await call_next(request)
        return RedirectResponse("/setup", status_code=303)

    if path in {"/auth/login", "/auth/callback"}:
        return await call_next(request)

    session_token = request.cookies.get("rokorag_console_session", "")
    try:
        auth = oidc_auth_service()
        principal = await asyncio.to_thread(auth.authenticate, session_token)
    except OidcUnavailableError:
        return PlainTextResponse('Sign-in verification is temporarily unavailable. Please try again.', status_code=503)
    except OidcAuthError:
        principal = None
    if principal is None:
        # A retired Console page is not a login destination. Existing protected pages
        # retain their destination and undergo the normal role check after sign-in.
        return_to = path if request.method == "GET" and console_route_roles("GET", path) is not None else "/"
        logging.getLogger("uvicorn.error").info("Console sign-in requested path=%r destination=%r", path, return_to)
        if request.headers.get('hx-request') == 'true':
            return PlainTextResponse('', headers={'HX-Redirect': f'/auth/login?return_to={return_to}', 'Cache-Control': 'no-store'})
        return RedirectResponse(f"/auth/login?return_to={return_to}", status_code=303)
    if not console_access_allowed(principal, request.method, path) and path != '/auth/logout':
        roles = console_route_roles(request.method, path)
        logging.getLogger("uvicorn.error").warning("Console access denied method=%s path=%r required_roles=%s",
                                                   request.method, path, roles if roles is not None else "unmapped")
        await record_audit(AuditContext.from_principal(principal), 'access.denied', 'denied', 'ROLE_REQUIRED', required=False)
        return templates.TemplateResponse(request=request, name='auth/access_error.html', status_code=403,
            context=dict(title='Permission required', error='This account does not have the role required for this operation. Ask your Identity administrator for access.',
                         action_url='/', action_label='Return to dashboard', offer_sign_out=True),
            headers={'Cache-Control': 'no-store', 'X-RokoRAG-Console-Error': 'true'})

    request.state.principal = principal
    request.state.audit_context = AuditContext.from_principal(principal)
    request.state.csrf_token = request.cookies.get("rokorag_csrf_token", "")
    if request.method in {"POST", "PUT", "PATCH", "DELETE"} and path != "/auth/logout":
        supplied_csrf = request.headers.get("x-csrf-token", "")
        try:
            valid_csrf = auth.csrf_is_valid(session_token, supplied_csrf)
        except OidcAuthError:
            valid_csrf = False
        if not valid_csrf:
            await record_audit(request.state.audit_context, 'access.denied', 'denied', 'INVALID_REQUEST_TOKEN', required=False)
            return templates.TemplateResponse(request=request, name='auth/access_error.html', status_code=403,
                context=dict(title='Reload this page to continue', error='Your Console request token is invalid or expired. Reload the page, then try again. No changes were made.',
                             action_url=path, action_label='Reload page'),
                headers={'Cache-Control': 'no-store', 'X-RokoRAG-Console-Error': 'true'})
    if gated_path(path) or (path == '/' and console_access_allowed(principal, 'GET', first_index.URL)):
        try:
            step, _, choices = await asyncio.to_thread(read_state)
        except (psycopg.Error, KeyError):
            return PlainTextResponse('Indexing setup status is unavailable. Check the database and retry.', status_code=503)
        if gated_path(path) and step in PIPELINE:
            return first_index.redirect(request, first_index.URL)
        request.state.first_index_step = step
        request.state.first_index_choices = choices
    return await call_next(request)


@app.get("/setup", response_class=HTMLResponse)
def identity_setup(request: Request) -> HTMLResponse:
    return setup_response(request)


@app.get("/setup/install-password")
def install_password_prompt() -> JSONResponse:
    """Supply the Console login theme with the installation-wide password prompt flag.

    The public response accepts no account identifier and must be refreshed on
    each sign-in so replacing the temporary credential takes effect immediately.
    """
    pending = identity_bootstrap_service().repository.install_password_pending()
    headers = {"Cache-Control": "no-store"}
    if os.environ.get("ROKORAG_WSLC_HELP") == "1":
        headers["X-RokoRAG-Help"] = "/static/wslc-help/recover.html"
    return JSONResponse(pending, headers=headers)


@app.get("/auth/login")
def login(request: Request, return_to: str = "/") -> RedirectResponse:
    try:
        start = oidc_auth_service().begin_login(return_to)
    except OidcAuthError as exc:
        return RedirectResponse(f"/setup?auth_error={str(exc)}", status_code=303)
    response = RedirectResponse(start.authorization_url, status_code=303)
    response.set_cookie(
        "rokorag_oidc_transaction",
        start.transaction_token,
        httponly=True,
        secure=console_public_url().startswith("https://"),
        samesite="lax",
        max_age=600,
    )
    return response


@app.get("/auth/callback")
async def login_callback(request: Request) -> Any:
    error = request.query_params.get("error")
    if error:
        await record_audit(AuditContext("", "", "", "", str(uuid4()), "unknown"), "session.login", "failed", "LOGIN_REJECTED", required=False)
        description = request.query_params.get("error_description") or error
        return templates.TemplateResponse(
            request=request,
            name="auth/error.html",
            context={"error": f"Keycloak sign-in was not completed: {description}"},
            status_code=400,
        )
    code = request.query_params.get("code", "")
    state = request.query_params.get("state", "")
    transaction = request.cookies.get("rokorag_oidc_transaction", "")
    try:
        result = await asyncio.to_thread(oidc_auth_service().complete_login, transaction, state, code)
        bootstrap = identity_bootstrap_service().get_state()
        if bootstrap.status == "awaiting_login_verification":
            if not result.principal.is_pipeline_administrator:
                oidc_auth_service().logout(result.session_token)
                raise OidcAuthError("Sign in with the selected initial administrator to finish setup.")
            completed = identity_bootstrap_service().complete_after_verified_administrator(result.principal.subject)
            if (completed.identity_admin_granted_at and completed.initial_identity_subject == result.principal.subject
                    and not bootstrap.identity_admin_granted_at):
                oidc_auth_service().repository.record_initial_identity_grant(result.session_token, result.principal.subject)
        if result.fresh_authentication and (result.principal.is_identity_administrator or
                bootstrap.identity_admin_auto_assign and result.principal.is_pipeline_administrator):
            # Retirement eligibility only. A failure here must never reject a
            # sign-in that has already been verified and given a session.
            try:
                identity_bootstrap_service().record_verified_login(result.principal.subject)
            except IdentityBootstrapError:
                await record_audit(AuditContext.from_principal(result.principal), "identity.retirement",
                                   "failed", "RETIREMENT_ELIGIBILITY_UNAVAILABLE", required=False)
    except (OidcAuthError, IdentityBootstrapError) as exc:
        await record_audit(AuditContext("", "", "", "", str(uuid4()), "unknown"), "session.login", "failed", "LOGIN_REJECTED", required=False)
        return templates.TemplateResponse(
            request=request,
            name="auth/error.html",
            context={"error": str(exc)},
            status_code=403,
        )

    await record_audit(AuditContext.from_principal(result.principal), "session.login", "succeeded", "COMPLETED", required=False)
    requested = urlparse(result.return_to).path
    destination = result.return_to if console_route_roles("GET", requested) is not None else "/"
    # Completing administrator verification is the one-time invitation to onboarding.
    # Later sign-ins and launches of the Console use the ordinary Dashboard route.
    if destination == '/' and bootstrap.status == 'awaiting_login_verification':
        destination = first_index.URL
    logging.getLogger("uvicorn.error").info("Console login verified requested=%r destination=%r",
                                            requested, urlparse(destination).path)
    response = RedirectResponse(destination, status_code=303)
    secure = console_public_url().startswith("https://")
    response.set_cookie(
        "rokorag_console_session",
        result.session_token,
        httponly=True,
        secure=secure,
        samesite="lax",
        max_age=12 * 60 * 60,
    )
    response.set_cookie(
        "rokorag_csrf_token",
        result.csrf_token,
        httponly=False,
        secure=secure,
        samesite="strict",
        max_age=12 * 60 * 60,
    )
    response.delete_cookie("rokorag_oidc_transaction")
    return response


@app.post("/auth/logout")
async def logout(request: Request) -> Any:
    session_token = request.cookies.get("rokorag_console_session", "")
    form = await request.form()
    csrf_token = str(form.get("csrf_token") or "")
    try:
        auth = oidc_auth_service()
        if not auth.csrf_is_valid(session_token, csrf_token):
            return PlainTextResponse("The Console request token is invalid.", status_code=403)
        principal = await asyncio.to_thread(auth.authenticate, session_token)
        destination = auth.logout(session_token)
        if principal is not None:
            await record_audit(AuditContext.from_principal(principal), "session.logout", "succeeded", "COMPLETED", required=False)
    except OidcAuthError as exc:
        return templates.TemplateResponse(
            request=request,
            name="auth/error.html",
            context={"error": str(exc)},
            status_code=500,
        )
    response = RedirectResponse(destination, status_code=303)
    response.delete_cookie("rokorag_console_session")
    response.delete_cookie("rokorag_csrf_token")
    return response


@app.get("/auth/logout", response_class=HTMLResponse)
def confirm_logout(request: Request) -> HTMLResponse:
    if request.state.principal is None:
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse(request=request, name="auth/logout.html")


@app.get("/", response_class=HTMLResponse)
def index(request: Request) -> HTMLResponse:
    """Render the signed-in Dashboard with role-appropriate setup links and saved indexing status."""
    try:
        setup_steps, setup_error = setup_checklist_service().remaining_steps(), ''
        setup_steps = [step for step in setup_steps if console_access_allowed(request.state.principal, 'GET', step.href.split('?')[0])]
    except SetupChecklistError as error:
        setup_steps, setup_error = [], str(error)
    return templates.TemplateResponse(
        request=request,
        name="admin/dashboard.html",
        context={"service_links": NavigationService.from_environment().links(
            identity_administrator=bool(request.state.principal and request.state.principal.is_identity_administrator),
            pipeline_administrator=bool(request.state.principal and request.state.principal.is_pipeline_administrator),
            no_auth=identity_bootstrap_service().get_state().identity_mode == "no_auth"),
                 "release_version": os.environ.get("ROKORAG_RELEASE_VERSION"),
                 "setup_steps": setup_steps, "setup_error": setup_error},
    )


@app.get("/services/bifrost")
def bifrost_ui() -> Any:
    """Open model management through the existing identity setup gate."""
    return open_bifrost(identity_bootstrap_service().get_state())


@app.get("/services/litellm", include_in_schema=False)
def legacy_model_gateway_link() -> RedirectResponse:
    """Redirect bookmarks to the canonical model gateway route."""
    return RedirectResponse("/services/bifrost", status_code=303)


@app.get("/services/signoz")
def signoz_ui(request: Request) -> Any:
    if os.environ.get("ROKORAG_OBSERVABILITY_ENABLED", "true").lower() == "false":
        return templates.TemplateResponse(
            request=request, name="admin/monitoring_disabled.html", context={}
        )
    from shared.public_urls import from_environment
    return RedirectResponse(from_environment("SIGNOZ_PUBLIC_URL"), status_code=303)


@app.get("/admin/ai", response_class=HTMLResponse)
def ai_config(request: Request, tab: str = 'providers') -> HTMLResponse:
    active_tab = tab if tab in {'parsing', 'embeddings', 'models', 'providers'} else 'providers'
    resources, resources_error = None, ''
    if active_tab == 'parsing':
        try:
            resources = parsing_resources()
        except ValueError as exc:
            resources_error = str(exc)
    return templates.TemplateResponse(request=request, name="admin/ai_config.html",
                                      context={'active_tab': active_tab, 'parsing_resources': resources,
                                               'parsing_resources_error': resources_error})


def docling_ocr_response(request: Request, *, message: str = '', error: str = '') -> HTMLResponse:
    try:
        choice = indexing_service().docling_ocr()
        enabled = choice['enabled']
        if type(enabled) is not bool:
            raise IndexingServiceError('RokoRAG returned an invalid Docling OCR setting.')
    except (IndexingServiceError, KeyError) as exc:
        enabled = None
        error = error or str(exc)
    return templates.TemplateResponse(request=request, name='admin/partials/docling_ocr.html',
                                      context={'enabled': enabled, 'message': message, 'error': error})


@app.get('/admin/ai/parsing/ocr', response_class=HTMLResponse)
def docling_ocr_config(request: Request) -> HTMLResponse:
    return docling_ocr_response(request)


@app.post('/admin/ai/parsing/ocr', response_class=HTMLResponse)
async def save_docling_ocr_config(request: Request) -> HTMLResponse:
    form = await request.form()
    value = form.get('enabled')
    if value not in {'true', 'false'}:
        return docling_ocr_response(request, error='Choose whether OCR is on or off.')
    try:
        audit_call(request.state.audit_context, 'configuration.change', 'save_docling_ocr_config', lambda: indexing_service().save_docling_ocr(value == 'true'))
    except IndexingServiceError as exc:
        return docling_ocr_response(request, error=str(exc))
    return docling_ocr_response(request, message='OCR setting saved. New parsing uses this choice.')


_ENRICHMENT_NAMES = ('code', 'formula')


@app.get('/admin/ai/parsing/model-status', response_class=HTMLResponse)
def docling_model_status(request: Request):
    from html import escape
    try:
        result = indexing_service().docling_model_status()
        state = escape(str(result['state']))
        progress = f"{int(result.get('bytes', 0)) / 1024**2:.1f} / {int(result['total_bytes']) / 1024**2:.1f} MiB"
        message = escape(str(result.get('message', '')))
        return HTMLResponse(f'<p>Code/formula model: {state} ({progress}). {message}</p>'
                            + ('<p>Preparation will retry automatically in 30 seconds while enabled.</p>' if state == 'failed' else ''))
    except (IndexingServiceError, KeyError, TypeError, ValueError) as error:
        return HTMLResponse('<p>Model status unavailable: ' + escape(str(error)) + '</p>')


def docling_options_response(request: Request, *, message: str = '', error: str = '') -> HTMLResponse:
    ocr_enabled, choices, timeout_seconds, gpu_available = None, None, None, False
    audio_available = audio_enabled = False
    try:
        result = indexing_service().docling_parsing_options()
        audio_available, audio_enabled = result['audio_available'], result['audio_enabled']
        ocr_enabled, choices, timeout_seconds, gpu_available = (
            result['ocr_enabled'], result['choices'], result['timeout_seconds'], result['gpu_available'])
        if type(ocr_enabled) is not bool or type(gpu_available) is not bool or \
                type(timeout_seconds) is not int or not 30 <= timeout_seconds <= 3600 or \
                set(choices) != set(_ENRICHMENT_NAMES) or any(
                    type(choices[name]) is not bool for name in _ENRICHMENT_NAMES):
            raise IndexingServiceError('RokoRAG returned invalid Docling parsing options.')
    except (IndexingServiceError, KeyError, TypeError) as exc:
        ocr_enabled, choices, timeout_seconds = None, None, None
        error = error or str(exc)
    return templates.TemplateResponse(
        request=request, name='admin/partials/docling_options.html',
        context={'ocr_enabled': ocr_enabled, 'choices': choices, 'timeout_seconds': timeout_seconds,
                 'gpu_available': gpu_available, 'audio_enabled': audio_enabled, 'audio_available': audio_available,
                 'windows_runtime': windows_runtime(),
                 'message': message, 'error': error})


@app.get('/admin/ai/parsing/options', response_class=HTMLResponse)
def docling_options_config(request: Request) -> HTMLResponse:
    return docling_options_response(request)


@app.post('/admin/ai/parsing/options', response_class=HTMLResponse)
async def save_docling_options_config(request: Request) -> HTMLResponse:
    form = await request.form()
    if any(name not in {'ocr_enabled', 'audio_enabled', 'timeout_seconds', *_ENRICHMENT_NAMES} for name in form):
        return docling_options_response(request, error='Invalid parsing option.')
    if any(value != 'on' for name, value in form.items() if name != 'timeout_seconds'):
        return docling_options_response(request, error='Invalid parsing option value.')
    try:
        timeout_seconds = int(form['timeout_seconds'])
        if not 30 <= timeout_seconds <= 3600 or str(timeout_seconds) != form['timeout_seconds']:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        return docling_options_response(request, error='Docling timeout must be between 30 and 3600 seconds.')
    ocr_enabled = form.get('ocr_enabled') == 'on'
    try:
        current = indexing_service().docling_parsing_options()
        gpu_available = current['gpu_available']
        if type(gpu_available) is not bool:
            raise IndexingServiceError('RokoRAG returned invalid Docling parsing options.')
        choices = ({name: form.get(name) == 'on' for name in _ENRICHMENT_NAMES}
                   if gpu_available else None)
        audio = form.get('audio_enabled') == 'on' if current['audio_available'] else None
        audit_call(request.state.audit_context, 'configuration.change', 'save_docling_options_config', lambda: indexing_service().save_docling_parsing_options(ocr_enabled, choices, timeout_seconds, audio))
    except (IndexingServiceError, KeyError) as exc:
        return docling_options_response(request, error=str(exc))
    return docling_options_response(request, message='Parsing options saved. New parsing uses these choices.')


def docling_enrichments_response(request: Request, *, message: str = '', error: str = '') -> HTMLResponse:
    choices = None
    gpu_available = False
    try:
        result = indexing_service().docling_enrichments()
        choices = result['choices']
        gpu_available = result['gpu_available']
        if type(gpu_available) is not bool or set(choices) != set(_ENRICHMENT_NAMES) or any(
            type(choices[name]) is not bool for name in _ENRICHMENT_NAMES
        ):
            raise IndexingServiceError('RokoRAG returned invalid Docling enrichment settings.')
    except (IndexingServiceError, KeyError, TypeError) as exc:
        choices = None
        error = error or str(exc)
    return templates.TemplateResponse(
        request=request, name='admin/partials/docling_enrichments.html',
        context={'choices': choices, 'gpu_available': gpu_available, 'message': message, 'error': error})


@app.get('/admin/ai/parsing/enrichments', response_class=HTMLResponse)
def docling_enrichments_config(request: Request) -> HTMLResponse:
    return docling_enrichments_response(request)


@app.post('/admin/ai/parsing/enrichments', response_class=HTMLResponse)
async def save_docling_enrichments_config(request: Request) -> HTMLResponse:
    form = await request.form()
    choices = {name: form.get(name) == 'on' for name in _ENRICHMENT_NAMES}
    try:
        audit_call(request.state.audit_context, 'configuration.change', 'save_docling_enrichments_config', lambda: indexing_service().save_docling_enrichments(choices))
    except IndexingServiceError as exc:
        return docling_enrichments_response(request, error=str(exc))
    return docling_enrichments_response(request, message='Enrichment settings saved. New parsing uses these choices.')


@app.get("/admin/index-diagnostics/files", response_class=HTMLResponse)
def index_checker(request: Request, q: str = "", page: int = 1) -> HTMLResponse:
    """Render filename or path matches, retaining the entered query across result pages."""
    result = None
    error = ""
    if "q" in request.query_params:
        try:
            result = index_checker_service().search(q, page=page)
        except (IndexCheckerError, KeyError) as exc:
            error = str(exc) or "The index checker is not configured."
    return templates.TemplateResponse(
        request=request,
        name="admin/index_checker.html",
        context={"query": q, "result": result, "error": error},
    )


async def native_recovery_context():
    try:
        return await asyncio.to_thread(indexing_service().native_recovery_status)
    except IndexingServiceError:
        return None


@app.get("/admin/native-agent", response_class=HTMLResponse)
async def native_agent_diagnostics(request: Request) -> HTMLResponse:
    from shared.keycloak_audit import diagnostics as audit_diagnostics
    diagnostic = await native_agent_diagnostics_service().check()
    return templates.TemplateResponse(
        request=request,
        name="admin/native_agent.html",
        context={"diagnostic": diagnostic, "recovery": await native_recovery_context(),
                 "keycloak_audit": await asyncio.to_thread(audit_diagnostics)},
    )


@app.post("/admin/native-agent/test", response_class=HTMLResponse)
async def test_native_agent_connection(request: Request) -> HTMLResponse:
    from shared.keycloak_audit import diagnostics as audit_diagnostics
    diagnostic = await native_agent_diagnostics_service().check()
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/native_agent_diagnostic.html",
        context={"diagnostic": diagnostic, "recovery": await native_recovery_context(),
                 "keycloak_audit": await asyncio.to_thread(audit_diagnostics)},
    )


@app.get("/admin/folders", response_class=HTMLResponse)
def watched_folders(request: Request, edit_folder: UUID | None = None) -> HTMLResponse:
    # Both source discovery and connectivity checks can wait on Native. Render
    # the page first; HTMX loads the list independently after it is visible.
    return templates.TemplateResponse(
        request=request,
        name="admin/watched_folders.html",
        context={
            'edit_folder': edit_folder,
        },
    )


def storage_connection_context() -> dict[str, object]:
    try:
        capabilities = indexing_service().storage_capabilities()
        return {'native_connected': bool(capabilities.get('native') and capabilities.get('connected'))}
    except IndexingServiceError as exc:
        return {'native_connected': False, 'connection_error': str(exc)}


def storage_source_list_response(request: Request, *, message: str = '', error: str = '',
                                 credential_authorization: dict | None = None) -> HTMLResponse:
    guidance = watched_folder_guidance()
    return templates.TemplateResponse(request=request, name='admin/partials/storage_source_list.html',
        context={**guidance, **storage_connection_context(), 'source_message': message, 'source_error': error,
                 'credential_authorization': credential_authorization})


@app.get('/admin/storage-sources/list', response_class=HTMLResponse)
def storage_source_list(request: Request) -> HTMLResponse:
    return storage_source_list_response(request)


@app.get('/admin/storage-sources/status', response_class=HTMLResponse)
def storage_source_status(request: Request) -> HTMLResponse:
    context = storage_connection_context()
    try:
        service = watched_folder_service()
        context['sources'] = service.storage_sources()
        context['folders'] = service.list_folders()
    except WatchedFolderError:
        # Preserve displayed values if the status snapshot is unavailable.
        context['sources'] = []
        context['folders'] = []
    return templates.TemplateResponse(request=request,
        name='admin/partials/watched_folder_status.html', context=context)


@app.get('/admin/storage-sources/{source_id}/edit', response_class=HTMLResponse)
def edit_native_storage_source(request: Request, source_id: UUID) -> HTMLResponse:
    try:
        source = indexing_service().native_storage_source(str(source_id))
        return storage_source_dialog_response(request, source_id=str(source_id), revision=source['revision'],
            values=StorageSourceInput(display_name=source['display_name'], source_type=source['source_type'],
                                      source_location=source['source_location'], auth_mode='service_context'))
    except IndexingServiceError as exc:
        return HTMLResponse('<p role="alert">Unable to load source settings. Refresh the sources and retry.</p>')


@app.post('/admin/storage-sources/{source_id}/{action}', response_class=HTMLResponse)
async def native_storage_action(request: Request, source_id: UUID, action: str) -> HTMLResponse:
    form = await request.form()
    try:
        revision = int(form.get('revision', '-1'))
        if revision < 0:
            raise ValueError()
        if action == 'edit':
            try:
                audit_call(request.state.audit_context, 'storage.settings', 'native_storage_action', lambda: indexing_service().update_storage_source(str(source_id), storage_source_input(form), revision))
            except IndexingServiceError as exc:
                return storage_source_dialog_response(request, source_id=str(source_id), revision=revision,
                                                       values=storage_source_input(form), error=str(exc))
            response = HTMLResponse('')
            response.headers['HX-Trigger'] = 'sourcesChanged'
            return response
        result = audit_call(request.state.audit_context, 'storage.settings', 'native_storage_action', lambda: indexing_service().storage_action(str(source_id), action, revision))
        if action == 'reconnect' and result.get('credentials_required'):
            authorization = audit_call(request.state.audit_context, 'storage.settings', 'native_storage_action', lambda: indexing_service().create_credential_authorization(str(source_id)))
            authorization.update(source_id=str(source_id), revision=int(result.get('revision', revision)))
            return storage_source_list_response(request, credential_authorization=authorization)
        message = ('Probe: ' + (result.get('probe_message') or 'No probe result reported.')) if action == 'probe' else (
            'Location removed.' if action == 'remove' else '')
        if action == 'probe' and result.get('probe_succeeded') is False:
            return storage_source_list_response(request, error=message)
        return storage_source_list_response(request, message=message)
    except (IndexingServiceError, NativeAuditError, ValueError) as exc:
        return storage_source_list_response(request, error=str(exc) or 'Refresh and retry with the current source revision.')


@app.get('/admin/storage-sources/{source_id}/credential-authorizations/{request_id}', response_class=HTMLResponse)
def native_credential_authorization_status(request: Request, source_id: UUID, request_id: UUID,
                                           revision: int) -> HTMLResponse:
    try:
        authorization = indexing_service().credential_authorization(str(request_id))
        if authorization.get('state') == 'complete':
            result = indexing_service().storage_action(str(source_id), 'reconnect', revision,
                                                       credentials_authorized=True)
            if result.get('credentials_required'):
                return storage_source_list_response(request, error='The supplied credentials could not access this share.')
            return storage_source_list_response(request, message='Credentials saved by the Native Agent. Reconnect started.')
        if authorization.get('state') in {'cancelled', 'expired'}:
            return storage_source_list_response(request, error='Native credential authorization was cancelled or expired.')
        authorization.update(source_id=str(source_id), revision=revision)
        return storage_source_list_response(request, credential_authorization=authorization)
    except IndexingServiceError as exc:
        return storage_source_list_response(request, error=str(exc))


@app.get("/admin/storage-sources/new", response_class=HTMLResponse)
def new_storage_source(request: Request) -> HTMLResponse:
    return storage_source_dialog_response(request)


@app.get("/admin/storage-sources/dialog/close", response_class=HTMLResponse)
def close_storage_source_dialog() -> HTMLResponse:
    return HTMLResponse("")


@app.post("/admin/storage-sources", response_class=HTMLResponse)
async def create_storage_source(request: Request) -> HTMLResponse:
    values = storage_source_input(await request.form())
    try:
        require_native_storage()
        audit_call(request.state.audit_context, 'storage.settings', 'create_storage_source', lambda: indexing_service().create_storage_source(values))
    except IndexingServiceError as exc:
        return storage_source_dialog_response(request, values=values, error=str(exc))
    response = HTMLResponse("")
    from urllib.parse import urlsplit
    in_wizard = urlsplit(request.headers.get('HX-Current-URL', '')).path == first_index.URL
    response.headers["HX-Redirect"] = first_index.URL if in_wizard else "/admin/folders"
    return response


@app.get("/admin/folders/list", response_class=HTMLResponse)
def watched_folder_list(request: Request, source_id: str = "") -> HTMLResponse:
    try:
        folders = watched_folder_service().list_folders(source_id)
        error = ""
    except WatchedFolderError as exc:
        folders = []
        error = str(exc)
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/watched_folder_list.html",
        context={
            "folders": folders,
            "error": error,
            "show_source": not bool(source_id),
            "source_id": source_id,
        },
    )


@app.get("/admin/folders/new", response_class=HTMLResponse)
def new_watched_folder(request: Request, source_id: str = "") -> HTMLResponse:
    guidance = watched_folder_guidance(source_id)
    selected = guidance.get("selected_source")
    return watched_folder_dialog_response(
        request,
        values=WatchedFolderInput(
            source_id=selected.source_id if selected else "",
            folder_path="",
            include_patterns="\n".join(supported_include_patterns()),
        ),
    )


@app.get("/admin/folders/dialog/close", response_class=HTMLResponse)
def close_watched_folder_dialog() -> HTMLResponse:
    return HTMLResponse("")


@app.get("/admin/folders/tree", response_class=HTMLResponse)
def watched_folder_tree(
    request: Request, source_id: str, parent: str = ""
) -> HTMLResponse:
    service = watched_folder_service()
    try:
        folders = service.available_source_folders(source_id, parent)
        error = ""
    except WatchedFolderError as exc:
        folders = ()
        error = str(exc)
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/watched_folder_tree.html",
        context={
            "source_id": source_id,
            "folders": folders,
            "error": error,
            "selected_path": "",
        },
    )


@app.get("/admin/folders/close", response_class=HTMLResponse)
def close_watched_folder_editor(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/watched_folder_editor_empty.html",
    )


@app.get("/admin/folders/source-guidance", response_class=HTMLResponse)
def watched_folder_source_guidance(
    request: Request, source_id: str = ""
) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/source_folder_guidance.html",
        context=watched_folder_guidance(source_id),
    )


@app.get("/admin/folders/{folder_id}/edit", response_class=HTMLResponse)
def edit_watched_folder(request: Request, folder_id: UUID) -> HTMLResponse:
    try:
        folder = watched_folder_service().get_folder(folder_id)
        return watched_folder_form_response(
            request,
            values=folder,
            folder_id=str(folder_id),
        )
    except WatchedFolderError as exc:
        return watched_folder_form_response(
            request,
            folder_id=str(folder_id),
            errors={"form": str(exc)},
        )


@app.get("/admin/folders/{folder_id}", response_class=HTMLResponse)
def watched_folder_detail(request: Request, folder_id: UUID) -> HTMLResponse:
    try:
        service = watched_folder_service()
        folder = service.get_folder(folder_id)
        extensions = service.extension_counts(folder_id)
        error = ""
    except WatchedFolderError as exc:
        folder = None
        extensions = []
        error = str(exc)
    return templates.TemplateResponse(
        request=request,
        name="admin/watched_folder_detail.html",
        context={"folder": folder, "extensions": extensions, "error": error},
    )


@app.post("/admin/folders", response_class=HTMLResponse)
async def create_watched_folder(request: Request) -> HTMLResponse:
    """Verify and save the selected folder, returning dialog feedback or the inline editor."""
    form = await request.form()
    values = watched_folder_input(form)
    is_dialog = form.get("presentation") == "dialog"
    try:
        saved = audit_call(request.state.audit_context, 'storage.settings', 'create_watched_folder', lambda: watched_folder_service().create_folder(values))
    except WatchedFolderError as exc:
        errors = {**exc.errors, "form": str(exc)}
        if is_dialog:
            return watched_folder_dialog_response(
                request, values=values, errors=errors
            )
        return watched_folder_form_response(request, values=values, errors=errors)
    if is_dialog:
        from html import escape
        label = saved.folder_path if saved.folder_path != "." else "Source root"
        response = HTMLResponse(
            '<div id="watched-folder-add-status" hx-swap-oob="innerHTML">'
            f'Added and verified: {escape(label)}</div>'
        )
        response.headers["HX-Trigger"] = "foldersChanged"
        return response
    response = watched_folder_form_response(
        request,
        values=saved,
        folder_id=saved.folder_id,
        message=f"Added {saved.folder_path}.",
    )
    response.headers["HX-Trigger"] = "foldersChanged"
    return response


@app.post("/admin/folders/{folder_id}", response_class=HTMLResponse)
async def update_watched_folder(request: Request, folder_id: UUID) -> HTMLResponse:
    values = watched_folder_input(await request.form())
    try:
        audit_call(request.state.audit_context, 'storage.settings', 'update_watched_folder', lambda: watched_folder_service().update_folder(folder_id, values))
    except WatchedFolderError as exc:
        errors = {**exc.errors, "form": str(exc)}
        return watched_folder_form_response(
            request,
            values=values,
            folder_id=str(folder_id),
            errors=errors,
        )
    response = HTMLResponse("")
    response.headers["HX-Trigger"] = "foldersChanged"
    return response


@app.post("/admin/folders/{folder_id}/delete", response_class=HTMLResponse)
def delete_watched_folder(request: Request, folder_id: UUID) -> HTMLResponse:
    try:
        audit_call(request.state.audit_context, 'storage.settings', 'delete_watched_folder', lambda: watched_folder_service().delete_folder(folder_id))
    except WatchedFolderError as exc:
        return watched_folder_form_response(
            request,
            folder_id=str(folder_id),
            errors={"form": str(exc)},
        )
    response = HTMLResponse("")
    response.headers["HX-Trigger"] = "foldersChanged"
    return response


@app.get("/admin/ai/models", response_class=HTMLResponse)
def list_models(request: Request) -> HTMLResponse:
    try:
        models = model_service().list_models()
        used_model_ids = embedding_profile_service(request).get_used_model_ids()
        error = ""
    except (BifrostModelError, EmbeddingProfileError) as exc:
        models = []
        used_model_ids = set()
        error = str(exc)
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/model_list.html",
        context={"models": models, "used_model_ids": used_model_ids, "error": error},
    )


@app.get("/admin/ai/models/close", response_class=HTMLResponse)
def close_model_editor(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/model_editor_empty.html",
    )


@app.get("/admin/indexing", response_class=HTMLResponse)
def indexing_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request=request, name="admin/indexing.html", context={})


def _file_limit_panel(request, value=None, message='', error=''):
    """Render the current policy or submitted invalid value without replacing the indexing page."""
    if value is None:
        from shared.file_size_policy import read_limit_mb
        try:
            with psycopg.connect(os.environ['DATABASE_URL']) as conn:
                value = read_limit_mb(conn)
        except (psycopg.Error, KeyError):
            error = 'File size setting unavailable. Check database connectivity and migrations.'
    return templates.TemplateResponse(request=request, name='admin/partials/file_size_limit.html',
        context={'value': value, 'message': message, 'error': error}, headers={'Cache-Control': 'no-store'})


@app.get('/admin/indexing/file-size-limit', response_class=HTMLResponse)
def indexing_file_limit(request: Request):
    """Read the global whole-MB limit for the administrator's indexing page."""
    return _file_limit_panel(request)


@app.post('/admin/indexing/file-size-limit', response_class=HTMLResponse)
def configure_indexing_file_limit(request: Request, max_file_size_mb: str = Form('')):
    """Authorize and audit the submitted whole-MB policy, returning inline validation feedback."""
    from shared.file_size_policy import save_limit_mb
    principal = getattr(request.state, 'principal', None)
    if not principal or not principal.is_indexing_administrator:
        return HTMLResponse('Administrator sign-in is required.', status_code=403)

    def save():
        """Commit the setting before the audit records a successful change."""
        with psycopg.connect(os.environ['DATABASE_URL']) as conn:
            save_limit_mb(conn, max_file_size_mb)
    try:
        audit_call(request.state.audit_context, 'configuration.change', 'indexing_file_size', save)
    except ValueError as error:
        return _file_limit_panel(request, max_file_size_mb, error=str(error))
    except (psycopg.Error, KeyError):
        return _file_limit_panel(request, max_file_size_mb, error='Could not save the limit. Check database connectivity.')
    return _file_limit_panel(request, message='File size limit saved.')


def embedding_overflow_response(request, *, reset=False):
    from shared.embedding_overflow_stats import EmbeddingOverflowStats
    import psycopg
    try:
        service = EmbeddingOverflowStats()
        if reset:
            service.reset()
        stats, error = service.snapshot(), ''
    except (psycopg.Error, KeyError):
        stats, error = None, 'Chunk-size statistics are unavailable. Check database connectivity and migrations.'
    return templates.TemplateResponse(request=request,
        name='admin/partials/embedding_overflow_stats.html', context={'stats': stats, 'error': error})


@app.get('/admin/indexing/chunk-size-stats', response_class=HTMLResponse)
def embedding_overflow_stats(request: Request):
    return embedding_overflow_response(request)


@app.post('/admin/indexing/chunk-size-stats/reset', response_class=HTMLResponse)
def reset_embedding_overflow_stats(request: Request):
    return embedding_overflow_response(request, reset=True)


def schedule_dialog(request, folder_id, values=None, error='', exists=False):
    from shared.sync_schedule import SyncSchedule
    return templates.TemplateResponse(request=request, name='admin/partials/sync_schedule_dialog.html',
        context={'folder_id':folder_id, 'values':values or SyncSchedule().model_dump(),
                 'error':error, 'exists':exists})


@app.get('/admin/indexing/folders/{folder_id}/schedule', response_class=HTMLResponse)
def edit_sync_schedule(request: Request, folder_id: UUID):
    try:
        saved=indexing_service().sync_schedule(folder_id)
        return schedule_dialog(request,folder_id,saved.get('config'),exists=bool(saved))
    except IndexingServiceError as exc:
        return schedule_dialog(request,folder_id,error=str(exc))


async def schedule_form(request):
    form=await request.form()
    return dict(kind=form.get('kind','daily'),enabled=form.get('enabled') == 'on',
                timezone=form.get('timezone','UTC'),time=form.get('time','02:00'),
                interval_minutes=form.get('interval_minutes','60'),day=form.get('day','1'),
                weekdays=form.getlist('weekdays'),expression=form.get('expression',''))


def validate_schedule_form(values):
    from shared.sync_schedule import SyncSchedule
    from pydantic import ValidationError
    # Weekday selection only matters for weekly schedules.
    if values['kind'] != 'weekly' and not values['weekdays']:
        values['weekdays']=[1]
    try:
        return SyncSchedule.model_validate(values)
    except ValidationError as exc:
        raise ValueError('; '.join(e['msg'].removeprefix('Value error, ') for e in exc.errors())) from exc


@app.post('/admin/indexing/schedules/preview', response_class=HTMLResponse)
async def preview_schedule_dialog(request: Request):
    try:
        config=validate_schedule_form(await schedule_form(request))
        preview=config.preview()
        error=''
    except ValueError as exc:
        preview=None
        error=str(exc)
    return templates.TemplateResponse(request=request,name='admin/partials/sync_schedule_preview.html',
        context={'preview':preview,'error':error})


@app.post('/admin/indexing/folders/{folder_id}/schedule', response_class=HTMLResponse)
async def save_schedule_dialog(request: Request, folder_id: UUID):
    values=await schedule_form(request)
    try:
        config=validate_schedule_form(values)
        indexing_service().sync_schedule(folder_id,config.model_dump())
    except (ValueError,IndexingServiceError) as exc:
        return schedule_dialog(request,folder_id,values,str(exc),exists=True)
    return HTMLResponse('', headers={'HX-Trigger':'sync-schedule-changed'})


@app.post('/admin/indexing/folders/{folder_id}/schedule/remove', response_class=HTMLResponse)
def remove_schedule_dialog(request: Request, folder_id: UUID):
    try:
        indexing_service().sync_schedule(folder_id,delete=True)
    except IndexingServiceError as exc:
        return schedule_dialog(request,folder_id,error=str(exc),exists=True)
    return HTMLResponse('', headers={'HX-Trigger':'sync-schedule-changed'})


@app.get("/admin/indexing/overview", response_class=HTMLResponse)
def indexing_overview(request: Request, error: str = "") -> HTMLResponse:
    try:
        data = indexing_service().overview()
    except IndexingServiceError as exc:
        response = templates.TemplateResponse(request=request, name="admin/partials/indexing_overview.html",
            context={'folders':[], 'totals':None, 'error':error or str(exc)})
        response.headers['HX-Reswap'] = 'none'
        return response
    embedding_status_unknown = False
    try:
        ready = embedding_profile_service(request).get_active_route() is not None
    except EmbeddingProfileError as exc:
        ready, error = False, error or str(exc)
        embedding_status_unknown = True
    try:
        sources = {source.source_id: source for source in indexing_service().storage_sources()}
    except IndexingServiceError:
        sources = {}
    folders = []
    for folder in data['folders']:
        folder = dict(folder)
        folder['blockers'] = indexing_blockers(folder, sources.get(str(folder.get('source_id'))),
                                               embedding_ready=ready,
                                               embedding_status_unknown=embedding_status_unknown)
        folders.append(folder)
    return templates.TemplateResponse(request=request, name="admin/partials/indexing_overview.html",
        context={**data, 'folders':folders, 'has_embedding_profile':ready,
                 'embedding_status_unknown':embedding_status_unknown, 'error':error})



@app.get('/admin/indexing/activity-progress', response_class=HTMLResponse)
def indexing_activity_progress(request: Request) -> HTMLResponse:
    try:
        items, error = indexing_service().activity_progress(), ''
    except (IndexingServiceError, KeyError, TypeError):
        items, error = [], 'Live progress is temporarily unavailable. Retrying automatically.'
    return templates.TemplateResponse(request=request, name='admin/partials/activity_progress.html',
        context={'items': items, 'error': error})


@app.get("/admin/indexing/queue-status", response_class=HTMLResponse)
def indexing_queue_status(request: Request) -> HTMLResponse:
    try:
        items, error = indexing_service().queue_status(), ""
    except (IndexingServiceError, KeyError, TypeError):
        items, error = [], "Workflow producer visibility is temporarily unavailable."
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/queue_status.html",
        context={"items": items, "error": error},
    )


def indexing_action(request: Request, action, **kwargs) -> HTMLResponse:
    error = ""
    try:
        action(**kwargs)
    except IndexingServiceError as exc:
        error = str(exc)
    return indexing_overview(request, error=error)


@app.post("/admin/indexing/reindex/update", response_class=HTMLResponse)
def update_index(request: Request, folder_id: str) -> HTMLResponse:
    return indexing_action(request, indexing_service().update_index, folder_id=folder_id)


@app.post("/admin/indexing/clear-completed-counters", response_class=HTMLResponse)
def clear_completed_index_counters(request: Request) -> HTMLResponse:
    return indexing_action(request, indexing_service().clear_completed_counters)


@app.post('/admin/indexing/folders/{folder_id}/retry', response_class=HTMLResponse)
def retry_incomplete_files(request: Request, folder_id: UUID):
    return indexing_action(request,indexing_service().retry_incomplete,folder_id=folder_id)


@app.post("/admin/indexing/reindex/full", response_class=HTMLResponse)
def full_reindex(request: Request, folder_id: str) -> HTMLResponse:
    return indexing_action(request, indexing_service().full_reindex, folder_id=folder_id)


@app.post("/admin/indexing/jobs/{job_id}/cancel", response_class=HTMLResponse)
def cancel_index_job(request: Request, job_id: str) -> HTMLResponse:
    return indexing_action(request, indexing_service().cancel_job, job_id=job_id)


@app.post("/admin/indexing/jobs/{job_id}/resume", response_class=HTMLResponse)
def resume_index_job(request: Request, job_id: str) -> HTMLResponse:
    return indexing_action(request, indexing_service().resume_job, job_id=job_id)


@app.get("/admin/indexing/jobs/{job_id}/failures", response_class=HTMLResponse)
def index_job_failures(request: Request, job_id: str) -> HTMLResponse:
    try:
        failures = indexing_service().get_failures(job_id)
        error = ""
    except IndexingServiceError as exc:
        failures = None
        error = str(exc)
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/index_failure_details.html",
        context={
            "failures": failures,
            "error": error,
            "signoz_url": "/services/signoz",
        },
    )


@app.get("/admin/ai/embedding", response_class=HTMLResponse)
def embedding_config(request: Request) -> HTMLResponse:
    # Let the renderer resolve the durable choice, including pending rebuilds.
    # Explicit selections are reserved for submitted edits, not the old profile.
    return embedding_config_response(request)


@app.get('/admin/ai/embedding/local-limit')
def local_embedding_limit(model_name: str) -> dict:
    try:
        limit = fastembed_model_service().input_token_limit(model_name)
    except FastEmbedModelError:
        limit = None
    return {'max_tokens': limit}


@app.get("/admin/ai/fastembed", response_class=HTMLResponse)
def fastembed_models(request: Request) -> HTMLResponse:
    return fastembed_model_list_response(request)


@app.get("/admin/ai/fastembed/download", response_class=HTMLResponse)
def new_fastembed_download(request: Request) -> HTMLResponse:
    return fastembed_download_form_response(request)


@app.get("/admin/ai/fastembed/download/close", response_class=HTMLResponse)
def close_fastembed_download(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="admin/partials/fastembed_model_editor_empty.html",
        context={},
    )


@app.post("/admin/ai/embedding/apply", response_class=HTMLResponse)
async def apply_embedding_config(request: Request) -> HTMLResponse:
    form = await request.form()
    route_type = str(form.get("route_type") or "")
    change_confirmed = str(form.get("confirm_change") or "").lower() == "yes"
    from console.services.numeric_input import parse_count
    count_inputs = {
        'embedding_batch_size': str(form.get('embedding_batch_size', default_embedding_batch_size(route_type))),
        'chunk_target_tokens': str(form.get('chunk_target_tokens', '400')),
    }
    count_errors = []
    try:
        embedding_batch_size = parse_count(count_inputs['embedding_batch_size'], allow_k=False)
    except ValueError as exc:
        count_errors.append(f'Chunks per embedding request: {exc}')
        embedding_batch_size = 0
    try:
        chunk_target_tokens = parse_count(count_inputs['chunk_target_tokens'])
    except ValueError as exc:
        count_errors.append(f'Target chunk size: {exc}')
        chunk_target_tokens = 0
    if route_type == "cloud_bifrost":
        model_id = str(form.get("cloud_model_id") or "")
        try:
            chunk_chars = int(str(form['chunk_chars'])) if form.get('chunk_chars') else None
        except ValueError:
            chunk_chars = 0
        try:
            vector_dimensions = int(str(form.get("cloud_vector_dimensions") or "0"))
        except ValueError:
            vector_dimensions = 0
        try:
            if count_errors:
                raise EmbeddingProfileError(' '.join(count_errors))
            EmbeddingProfileService.validate_chunk_target(chunk_target_tokens)
            EmbeddingProfileService.validate_batch_size(embedding_batch_size)
            model = model_service().get_model(model_id)
            if not model.is_active or model.mode != "embedding":
                raise EmbeddingProfileError("Select an active Bifrost embedding model.")
            profiles = embedding_profile_service(request)
            profiles.validate_batch_size(embedding_batch_size)
            profiles.replace_pending = change_confirmed and form.get('replace_pending') == 'yes'
            from shared.cloud_embedding_policy import cloud_preparation
            from shared.embedding_policy import EmbeddingPolicyError
            try:
                prepared = cloud_preparation(str(model.bifrost_params.get('model') or f'{model.provider}/{model.provider_model_name}'), chunk_chars, chunk_target_tokens)
                chunk_chars = prepared.policy.max_tokens if prepared.policy.tokenizer == 'unicode-characters' else None
            except EmbeddingPolicyError as error:
                raise EmbeddingProfileError(str(error)) from None
            if not change_confirmed and embedding_selection_changed(
                profiles,
                route_type=route_type,
                model_reference=model.model_id,
                vector_dimensions=vector_dimensions,
                chunk_chars=chunk_chars, chunk_target_tokens=chunk_target_tokens,
            ):
                document_count = profiles.count_indexed_documents()
                if document_count:
                    selection = CloudEmbeddingSelection(
                        model_id=model.model_id,
                        model_name=model.model_name,
                        vector_dimensions=vector_dimensions,
                        embedding_batch_size=embedding_batch_size,
                        chunk_chars=chunk_chars, chunk_target_tokens=chunk_target_tokens,
                    )
                    return embedding_config_response(
                        request,
                        selection=selection,
                        displayed_route="cloud_bifrost",
                        pending_change={
                            "document_count": document_count,
                            "replace_pending": form.get('replace_pending') == 'yes',
                            "route_type": route_type,
                            "cloud_model_id": model.model_id,
                            "cloud_vector_dimensions": vector_dimensions,
                            "chunk_chars": chunk_chars,
                            "embedding_batch_size": embedding_batch_size,
                            "chunk_target_tokens": chunk_target_tokens,
                        },
                    )
            selection = audit_call(request.state.audit_context, 'configuration.change', 'apply_embedding_config', lambda: profiles.set_cloud_selection(model, vector_dimensions, embedding_batch_size, chunk_chars, chunk_target_tokens))
            return embedding_config_response(
                request,
                selection=selection,
                message=(
                    (f"Re-embedding queued for {selection.model_name}; documents remain searchable while replacements are prepared."
                     if pending_embedding_rebuild()
                     else f"Cloud · Bifrost is now active with {selection.model_name}.")
                ),
                displayed_route="cloud_bifrost",
            )
        except (BifrostModelError, EmbeddingProfileError) as exc:
            return embedding_config_response(
                request, error=str(exc), displayed_route="cloud_bifrost", count_inputs=count_inputs,
                selection=CloudEmbeddingSelection(model_id, '', vector_dimensions, embedding_batch_size, chunk_chars, chunk_target_tokens)
            )

    if route_type == "local_fastembed":
        model_name = str(form.get("local_model_name") or "")
        try:
            if count_errors:
                raise EmbeddingProfileError(' '.join(count_errors))
            EmbeddingProfileService.validate_chunk_target(chunk_target_tokens)
            EmbeddingProfileService.validate_batch_size(embedding_batch_size)
            model = fastembed_model_service().get_model(model_name)
            profiles = embedding_profile_service(request)
            profiles.validate_batch_size(embedding_batch_size)
            profiles.replace_pending = change_confirmed and form.get('replace_pending') == 'yes'
            if not change_confirmed and embedding_selection_changed(
                profiles,
                route_type=route_type,
                model_reference=model.model_name,
                vector_dimensions=model.dimensions,
                chunk_target_tokens=chunk_target_tokens,
            ):
                document_count = profiles.count_indexed_documents()
                if document_count:
                    return embedding_config_response(
                        request,
                        local_selection=LocalEmbeddingSelection(
                            model_name=model.model_name,
                            vector_dimensions=model.dimensions,
                            embedding_batch_size=embedding_batch_size, chunk_target_tokens=chunk_target_tokens,
                        ),
                        displayed_route="local_fastembed",
                        pending_change={
                            "document_count": document_count,
                            "replace_pending": form.get('replace_pending') == 'yes',
                            "route_type": route_type,
                            "local_model_name": model.model_name,
                            "embedding_batch_size": embedding_batch_size,
                            "chunk_target_tokens": chunk_target_tokens,
                        },
                    )
            downloaded = False
            if not model.downloaded:
                model = audit_call(request.state.audit_context, 'configuration.change', 'apply_embedding_config', lambda: fastembed_model_service().download_model(model_name))
                downloaded = True
            local_selection = audit_call(request.state.audit_context, 'configuration.change', 'apply_embedding_config', lambda: profiles.set_local_selection(
                model.model_name, model.dimensions, embedding_batch_size, chunk_target_tokens
            ))
            response = embedding_config_response(
                request,
                local_selection=local_selection,
                message=(
                    (f"Downloaded {model.model_name}. " if downloaded else "")
                    + (f"Re-embedding queued for {model.model_name}; documents remain searchable while replacements are prepared."
                       if pending_embedding_rebuild()
                       else f"Local · FastEmbed is now active with {model.model_name}.")
                ),
                displayed_route="local_fastembed",
            )
            if downloaded:
                response.headers["HX-Trigger"] = "fastembedModelsChanged"
            return response
        except (FastEmbedModelError, EmbeddingProfileError) as exc:
            return embedding_config_response(
                request, error=str(exc), displayed_route="local_fastembed", count_inputs=count_inputs,
                local_selection=LocalEmbeddingSelection(model_name, 0, embedding_batch_size, chunk_target_tokens)
            )

    return embedding_config_response(
        request,
        error="Select either Cloud · Bifrost or Local · FastEmbed.",
    )


@app.post("/admin/ai/embedding/cloud/clear", response_class=HTMLResponse)
async def clear_cloud_embedding_selection(request: Request) -> HTMLResponse:
    model_id = str((await request.form()).get('model_id') or '')
    try:
        if not model_id:
            raise EmbeddingProfileError('Select a saved cloud configuration to clear.')
        audit_call(request.state.audit_context, 'configuration.change', 'clear_cloud_embedding_selection', lambda: embedding_profile_service(request).clear_cloud_selection(model_id))
        response = embedding_config_response(request, message='Cloud selection cleared. Models and indexed data were retained. Select and apply an embedding configuration before using cloud embeddings.')
        response.headers['HX-Trigger'] = 'modelsChanged'
        return response
    except EmbeddingProfileError as exc:
        return embedding_config_response(request, error=str(exc))


def index_lifecycle_context(pending_change=None):
    from app.services.index_version_service import IndexVersionService
    service = IndexVersionService(os.environ.get('DATABASE_URL'))
    try:
        state = service.overview()
        if pending_change:
            profile = {'vector_dimensions': pending_change.get('cloud_vector_dimensions', 384),
                       'chunk_target_tokens': pending_change.get('chunk_target_tokens',400)}
            if pending_change['route_type']=='local_fastembed':
                profile['vector_dimensions'] = fastembed_model_service().get_model(pending_change['local_model_name']).dimensions
        else:
            active = next((v for v in state['versions'] if v['role']=='active'),None)
            profile = active['profile'] if active else None
        state['estimate'] = service.estimate(profile) if profile else None
        return state
    except Exception:
        return {'versions':[], 'retention_days':7, 'estimate':None,
                'error':'Index storage information could not be loaded.'}


@app.post('/admin/ai/embedding/operation', response_class=HTMLResponse)
async def start_index_operation(request: Request):
    from app.services.index_version_service import IndexVersionService, IndexVersionError
    form = await request.form()
    try:
        if form.get('confirm') != 'yes':
            raise EmbeddingRebuildError('Confirm the operation and its storage estimate first.')
        operation = str(form.get('operation','reindex'))
        state = IndexVersionService(os.environ.get('DATABASE_URL')).overview()
        active = next((v for v in state['versions'] if v['role']=='active'),None)
        if not active:
            raise EmbeddingRebuildError('Configure an embedding model first.')
        target = dict(active['profile'])
        profiles = embedding_profile_service(request)
        selection = (profiles.get_cloud_selection() if target['route_type']=='cloud_bifrost'
                     else profiles.get_local_selection())
        if selection:
            target['embedding_batch_size'] = selection.embedding_batch_size
        audit_call(request.state.audit_context, 'configuration.change', 'start_index_operation', lambda: EmbeddingRebuildService(os.environ.get('DATABASE_URL'), audit_context=request.state.audit_context).schedule(target,
            operation=operation, replace=form.get('replace_pending')=='yes'))
        return embedding_config_response(request,message='Operation queued. Documents remain searchable while replacements are prepared.')
    except (EmbeddingRebuildError,IndexVersionError,RuntimeError,ValueError) as error:
        return embedding_config_response(request,error=str(error))


@app.post('/admin/ai/embedding/rebuild/{job_id}/activate', response_class=HTMLResponse)
async def activate_partial_index(request: Request, job_id: UUID):
    from app.services.index_version_service import IndexVersionError
    try:
        if (await request.form()).get('confirm') != 'yes':
            raise EmbeddingRebuildError('Confirm the reduced search coverage first.')
        audit_call(request.state.audit_context, 'configuration.change', 'activate_partial_index', lambda: EmbeddingRebuildService(os.environ.get('DATABASE_URL'), audit_context=request.state.audit_context).activate_partial(job_id))
        return embedding_config_response(request,message='Searches now use the chosen model. Outstanding documents remain listed.')
    except (EmbeddingRebuildError,IndexVersionError) as error:
        return embedding_config_response(request,error=str(error))


@app.post('/admin/ai/embedding/index/{index_id}/{action}', response_class=HTMLResponse)
async def manage_prior_index(request: Request, index_id: UUID, action: str):
    from app.services.index_version_service import IndexVersionService,IndexVersionError
    try:
        if (await request.form()).get('confirm') != 'yes':
            raise IndexVersionError('Confirm this prior-index action first.')
        service=IndexVersionService(os.environ.get('DATABASE_URL'))
        if action=='delete':
            audit_call(request.state.audit_context, 'configuration.change', 'manage_prior_index', lambda: service.delete_prior(index_id))
        elif action=='restore':
            audit_call(request.state.audit_context, 'configuration.change', 'manage_prior_index', lambda: service.restore(index_id))
        else:
            raise IndexVersionError('Unknown prior-index action.')
        return embedding_config_response(request,message='Prior index deleted.' if action=='delete' else 'Prior index restored; later additions and updates are not included in this snapshot.')
    except (IndexVersionError,RuntimeError,ValueError) as error:
        return embedding_config_response(request,error=str(error))


@app.post('/admin/ai/embedding/retention', response_class=HTMLResponse)
async def save_index_retention(request: Request):
    from app.services.index_version_service import IndexVersionService,IndexVersionError
    try:
        days=int(str((await request.form()).get('days','')))
        audit_call(request.state.audit_context, 'configuration.change', 'save_index_retention', lambda: IndexVersionService(os.environ.get('DATABASE_URL')).retention(days))
        return embedding_config_response(request,message='Prior index retention updated.')
    except (ValueError,IndexVersionError) as error:
        return embedding_config_response(request,error=str(error))


@app.post('/admin/ai/embedding/rebuild/{job_id}/resume', response_class=HTMLResponse)
async def resume_embedding_rebuild(request: Request, job_id: UUID) -> HTMLResponse:
    try:
        audit_call(request.state.audit_context, 'configuration.change', 'resume_embedding_rebuild', lambda: EmbeddingRebuildService(os.environ.get('DATABASE_URL'), audit_context=request.state.audit_context).resume(job_id))
        return embedding_config_response(request, message='Re-embedding resumed.')
    except EmbeddingRebuildError as exc:
        return embedding_config_response(request, error=str(exc))


@app.post('/admin/ai/embedding/rebuild/{job_id}/cancel', response_class=HTMLResponse)
async def cancel_embedding_rebuild(request: Request, job_id: UUID) -> HTMLResponse:
    try:
        audit_call(request.state.audit_context, 'configuration.change', 'cancel_embedding_rebuild', lambda: EmbeddingRebuildService(os.environ.get('DATABASE_URL'), audit_context=request.state.audit_context).cancel(job_id), recovery=True)
        return embedding_config_response(request, message='Re-embedding cancelled; the previous index remains active.')
    except EmbeddingRebuildError as exc:
        return embedding_config_response(request, error=str(exc))


@app.post("/admin/ai/embedding", response_class=HTMLResponse)
async def save_embedding_config(request: Request) -> HTMLResponse:
    form = await request.form()
    model_id = str(form.get("model_id") or "")
    try:
        vector_dimensions = int(str(form.get("vector_dimensions") or "0"))
    except ValueError:
        vector_dimensions = 0

    try:
        model = model_service().get_model(model_id)
        if not model.is_active or model.mode != "embedding":
            raise EmbeddingProfileError("Select an active Bifrost embedding model.")
        selection = audit_call(request.state.audit_context, 'configuration.change', 'save_embedding_config', lambda: embedding_profile_service(request).set_cloud_selection(model, vector_dimensions))
        return embedding_config_response(
            request,
            selection=selection,
            message=(f"Re-embedding queued for {selection.model_name}." if pending_embedding_rebuild()
                     else f"{selection.model_name} is now the cloud embedding model."),
            displayed_route="cloud_bifrost",
        )
    except (BifrostModelError, EmbeddingProfileError) as exc:
        return embedding_config_response(
            request, error=str(exc), displayed_route="cloud_bifrost"
        )


@app.post("/admin/ai/embedding/route", response_class=HTMLResponse)
async def save_embedding_route(request: Request) -> HTMLResponse:
    route_type = str((await request.form()).get("route_type") or "")
    try:
        if route_type == "local_fastembed":
            local_selection = embedding_profile_service(request).get_local_selection()
            if local_selection is None or not fastembed_model_service().get_model(local_selection.model_name).downloaded:
                raise EmbeddingProfileError("Download and select a FastEmbed model first.")
        audit_call(request.state.audit_context, 'configuration.change', 'save_embedding_route', lambda: embedding_profile_service(request).set_active_route(route_type))
        label = "local FastEmbed" if route_type == "local_fastembed" else "cloud Bifrost"
        return embedding_config_response(request, message=(f"Re-embedding queued for {label}."
                                                       if pending_embedding_rebuild() else
                                                       f"Embedding route changed to {label}."))
    except (EmbeddingProfileError, FastEmbedModelError) as exc:
        return embedding_config_response(request, error=str(exc))


@app.post("/admin/ai/fastembed/download", response_class=HTMLResponse)
async def download_fastembed_model(request: Request) -> HTMLResponse:
    model_name = str((await request.form()).get("model_name") or "")
    try:
        model = audit_call(request.state.audit_context, 'configuration.change', 'download_fastembed_model', lambda: fastembed_model_service().download_model(model_name))
        response = fastembed_download_form_response(
            request,
            message=f"Downloaded {model.model_name}.",
            completed=True,
        )
    except FastEmbedModelError as exc:
        response = fastembed_download_form_response(request, error=str(exc))
    response.headers["HX-Trigger"] = (
        '{"fastembedModelsChanged":{"target":"body"},"embeddingModelsChanged":{"target":"body"}}'
    )
    return response


@app.post("/admin/ai/fastembed/select", response_class=HTMLResponse)
async def select_fastembed_model(request: Request) -> HTMLResponse:
    model_name = str((await request.form()).get("model_name") or "")
    try:
        model = fastembed_model_service().get_model(model_name)
        if not model.downloaded:
            raise FastEmbedModelError("Download this FastEmbed model before selecting it.")
        local_selection = audit_call(request.state.audit_context, 'configuration.change', 'select_fastembed_model', lambda: embedding_profile_service(request).set_local_selection(
            model.model_name,
            model.dimensions,
        ))
        return embedding_config_response(
            request,
            local_selection=local_selection,
            message=(f"Re-embedding queued for {model.model_name}." if pending_embedding_rebuild()
                     else f"{model.model_name} is now the active local embedding model."),
            displayed_route="local_fastembed",
        )
    except (FastEmbedModelError, EmbeddingProfileError) as exc:
        return embedding_config_response(
            request, error=str(exc), displayed_route="local_fastembed"
        )


@app.post("/admin/ai/fastembed/delete", response_class=HTMLResponse)
async def delete_fastembed_model(request: Request) -> HTMLResponse:
    model_name = str((await request.form()).get("model_name") or "")
    try:
        usage = embedding_profile_service(request).get_fastembed_usage(model_name)
        if usage:
            raise FastEmbedModelError(
                f"Cannot remove this model because it is used by: {', '.join(usage)}."
            )
        audit_call(request.state.audit_context, 'configuration.change', 'delete_fastembed_model', lambda: fastembed_model_service().delete_model(model_name))
        response = fastembed_model_list_response(
            request,
            message=f"Removed {model_name}.",
        )
    except (FastEmbedModelError, EmbeddingProfileError) as exc:
        response = fastembed_model_list_response(request, error=str(exc))
    response.headers["HX-Trigger"] = "embeddingModelsChanged"
    return response


@app.get("/admin/ai/models/new", response_class=HTMLResponse)
def new_model(request: Request, source_id: UUID | None = None) -> HTMLResponse:
    """Open model registration, optionally selecting the provider chosen in first-run setup."""
    return model_form_response(
        request,
        model=BifrostModelInput(model_name="", source_id=str(source_id or ""), provider_model_name=""),
    )


@app.get("/admin/ai/models/{model_id}/edit", response_class=HTMLResponse)
def edit_model(request: Request, model_id: str) -> HTMLResponse:
    try:
        model = model_service().get_model(model_id)
        usage = embedding_profile_service(request).get_model_usage(model_id)
        return model_form_response(
            request,
            model=model,
            model_id=model_id,
            errors={"usage": ", ".join(usage)} if usage else None,
        )
    except (BifrostModelError, EmbeddingProfileError) as exc:
        return model_form_response(request, model_id=model_id, errors={"form": str(exc)})


@app.post("/admin/ai/models", response_class=HTMLResponse)
async def create_model(request: Request) -> HTMLResponse:
    values = model_input(await request.form())
    errors = values.validate()
    if errors:
        return model_form_response(request, model=values, errors=errors)
    try:
        saved = audit_call(request.state.audit_context, 'configuration.change', 'create_model', lambda: model_service().create_model(values))
    except BifrostModelError as exc:
        return model_form_response(request, model=values, errors={"form": str(exc)})

    response = model_form_response(
        request,
        model=saved,
        model_id=saved.model_id,
        message=f"Saved {saved.model_name}.",
    )
    response.headers["HX-Trigger"] = "modelsChanged"
    return response


@app.post("/admin/ai/models/{model_id}", response_class=HTMLResponse)
async def update_model(request: Request, model_id: str) -> HTMLResponse:
    values = model_input(await request.form())
    errors = values.validate()
    if errors:
        return model_form_response(request, model=values, model_id=model_id, errors=errors)
    try:
        original = model_service().get_model(model_id)
        profiles = embedding_profile_service(request)
        selected = profiles.get_cloud_selection()
        rebuild = EmbeddingRebuildService(os.environ.get('DATABASE_URL'), audit_context=request.state.audit_context).latest()
        in_use = ((profiles.get_active_route() == 'cloud_bifrost'
                   and selected is not None and selected.model_id == model_id
                   and profiles.count_indexed_documents() > 0)
                  or (rebuild is not None and rebuild['status'] in {'queued', 'running', 'failed', 'paused', 'review'}
                      and rebuild['target_profile']['route_type'] == 'cloud_bifrost'
                      and rebuild['target_profile']['model_reference'] == model_id))
        if in_use and (values.source_id != original.source_id
                       or values.provider_model_name != original.provider_model_name
                       or not values.is_active):
            raise EmbeddingProfileError('This embedding model is in use. Create a new model deployment and apply it to start re-embedding.')
        saved = audit_call(request.state.audit_context, 'configuration.change', 'update_model', lambda: model_service().update_model(model_id, values))
    except (BifrostModelError, EmbeddingProfileError) as exc:
        return model_form_response(request, model=values, model_id=model_id, errors={"form": str(exc)})

    response = model_form_response(
        request,
        model=saved,
        model_id=saved.model_id,
        message=f"Updated {saved.model_name}.",
    )
    response.headers["HX-Trigger"] = "modelsChanged"
    return response


@app.post("/admin/ai/models/{model_id}/delete", response_class=HTMLResponse)
def delete_model(request: Request, model_id: str) -> HTMLResponse:
    try:
        model = model_service().get_model(model_id)
        usage = embedding_profile_service(request).get_model_usage(model_id)
        if usage:
            profiles = ", ".join(usage)
            return model_form_response(
                request,
                model=model,
                model_id=model_id,
                errors={"form": f"Cannot delete this model because it is used by: {profiles}."},
            )
        audit_call(request.state.audit_context, 'configuration.change', 'delete_model', lambda: model_service().delete_model(model_id))
    except (BifrostModelError, EmbeddingProfileError) as exc:
        return model_form_response(request, model_id=model_id, errors={"form": str(exc)})

    response = model_form_response(
        request,
        message=f"Deleted {model.model_name}.",
        deleted=True,
    )
    response.headers["HX-Trigger"] = "modelsChanged"
    return response


def authorize_tool(request: Request, policy: str):
    from urllib.parse import urlsplit
    from shared.tool_permissions import request_path, signoz_read_allowed, signoz_write_allowed
    from shared.public_urls import from_environment
    if policy not in {'shared', 'administrator'}:
        return PlainTextResponse('Unknown tool policy.', status_code=403)
    auth = oidc_auth_service()
    try:
        principal = auth.authenticate(request.cookies.get('rokorag_console_session', ''))
    except OidcUnavailableError:
        return PlainTextResponse('Sign-in verification is temporarily unavailable.', status_code=503)
    except OidcAuthError:
        principal = None
    if principal is None:
        return RedirectResponse(console_public_url().rstrip('/') + '/auth/login', status_code=303)
    path = request_path(request.headers.get('x-forwarded-uri', ''))
    method = request.headers.get('x-forwarded-method', '')
    if path is None:
        return PlainTextResponse('Invalid tool request.', status_code=403)
    if policy == 'administrator':
        public = urlsplit(from_environment('SIGNOZ_PUBLIC_URL'))
        # Public HTTPS routing preserves the /logs prefix in forwarded headers.
        prefix = public.path.rstrip('/')
        if prefix:
            if path != prefix and not path.startswith(prefix + '/'):
                return PlainTextResponse('Invalid tool path.', status_code=403)
            path = path[len(prefix):] or '/'
        allowed = signoz_read_allowed(method, path)
        if not allowed and principal.is_pipeline_administrator and signoz_write_allowed(method, path):
            expected_origin = public.scheme + '://' + public.netloc
            allowed = request.headers.get('origin') == expected_origin
    else:
        if path.startswith('/gateway/'):
            path = path[len('/gateway'):]
        allowed = method in {'GET', 'HEAD'} and (path == '/dashboard/' or path.startswith('/dashboard/')
            or path in {'/api/overview', '/api/rawdata', '/api/version', '/api/entrypoints',
                        '/api/http/routers', '/api/http/services', '/api/http/middlewares',
                        '/api/tcp/routers', '/api/tcp/services', '/api/udp/routers', '/api/udp/services'})
    if not allowed:
        return PlainTextResponse('This account cannot perform this tool operation.', status_code=403)
    return PlainTextResponse('', status_code=200, headers={'Cache-Control': 'no-store'})
