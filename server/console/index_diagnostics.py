"""Provide the Console's index diagnostics pages and document sign-in flow.

The router renders the search tab, exchanges browser grants with Native, and
submits queries to the backend. Only an opaque, session-bound browser cookie
crosses requests. File lookup uses the adjacent metadata-only Console route.
"""
import hashlib
import os

from console.chat_clients import _post_chat
from starlette.concurrency import run_in_threadpool
from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from app.services.native_storage_service import NativeStorageError, NativeStorageService
from shared.console_request_context import console_storage_headers
from shared.public_urls import from_environment

URL = "/admin/index-diagnostics"
router = APIRouter()
templates = Jinja2Templates(directory="console/templates")


def cookie_name(request):
    """Scope the Native bearer cookie to one Console login, including after logout."""
    session = request.cookies["rokorag_console_session"]
    return "__Host-rokorag_diagnostics_" + hashlib.sha256(session.encode()).hexdigest()


def page(request, **context):
    """Render a non-cacheable search page with optional authorized rows or feedback."""
    return templates.TemplateResponse(request=request, name="admin/index_search.html",
        context=context, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


def native(operation, **fields):
    """Exchange one browser-session command over the paired Native gateway."""
    return NativeStorageService()._exchange("POST", "/documents/browser", {"operation": operation, **fields})


@router.get(URL)
def index(request: Request):
    """Display the empty query form without contacting search or starting consent."""
    return page(request)


@router.post(URL + "/login")
async def login(request: Request):
    """Start Entra document consent and retain the query when sign-in cannot start."""
    query = str((await request.form()).get("query", ""))
    if os.environ.get("MCP_IDENTITY_MODE") != "entra":
        return page(request, query=query, error="Organizational document sign-in requires Entra mode.")
    try:
        grant = await run_in_threadpool(native, "beginDiagnostics", origin=from_environment("CONSOLE_PUBLIC_URL").rstrip("/"))
        target = grant.get("redirect")
        if not target:
            return page(request, query=query, error="Native did not start organizational sign-in. Check its Entra configuration.")
        response = Response(headers={"HX-Redirect": target, "Cache-Control": "no-store"})
        response.set_cookie(cookie_name(request), grant["session"], secure=True, httponly=True, samesite="lax", path="/")
        return response
    except (NativeStorageError, ValueError, KeyError):
        return page(request, query=query, error="Document sign-in is unavailable. Check Native connectivity and document identity settings.")


@router.get(URL + "/callback")
def callback(request: Request, code: str = "", state: str = ""):
    """Complete the organizational grant bound to this browser, then discard its URL."""
    # The one-time authorization code must stay out of HTTP access logs.
    request.scope["query_string"] = b""
    try:
        native("callback", session=request.cookies.get(cookie_name(request), ""), code=code, state=state)
    except NativeStorageError:
        return page(request, error="Document sign-in expired or was denied.", login_required=True)
    return RedirectResponse(URL, status_code=303, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@router.post(URL)
async def search(request: Request):
    """Return authorized excerpts for a form query, or actionable dependency feedback."""
    async with request.form() as form:
        query = str(form.get("query", "")).strip()
    if not 1 <= len(query) <= 4000:
        return page(request, error="Enter a query between 1 and 4,000 characters.")
    token = request.cookies.get(cookie_name(request), "")
    try:
        base = os.environ.get("ROKORAG_URL", "http://rokorag:8000").rstrip("/")
        # Embedding and per-file access checks can each require a network round trip.
        status, payload = await run_in_threadpool(
            _post_chat, base + "/api/v1/index-diagnostics/search", {"query": query},
            {**console_storage_headers.get(), "X-RokoRAG-Document-Session": token},
            # UTF-8 excerpts, paths, and JSON escapes exceed the small chat-settings response limit.
            limit=1024 * 1024, timeout=60)
        if status == 401:
            return page(request, query=query, login_required=True)
        if status == 403:
            return page(request, query=query, error="The backend could not verify your indexing administrator session. Reload the Console and retry.")
        if status == 422:
            return page(request, query=query, error="Shorten the query and try again.")
        if status == 409:
            return page(request, query=query, error="The search index is not ready.")
        if status == 503 and payload.get("detail") in {
                "Installation document identity mode is unavailable", "Native file access checks are unavailable"}:
            return page(request, query=query, error=payload["detail"] + ". Check the deployment settings and Native connection, then retry.")
        if status != 200:
            return page(request, query=query, error="Search is unavailable. Check the search service and Native connection.")
        return page(request, query=query, results=payload["results"])
    except (OSError, ValueError, KeyError):
        return page(request, query=query, error="Search is unavailable. Check the search service and Native connection.")
