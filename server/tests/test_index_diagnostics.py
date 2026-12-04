"""Exercise diagnostic search navigation and document-access outcomes at the Console boundary.

Pytest drives the diagnostic router with synthetic Console and Native sessions.
Network dependencies are substituted so rendering and credential isolation run offline.
"""
import hashlib
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from console import index_diagnostics as diagnostics


@pytest.fixture
def client():
    """Create an HTTPS client with one indexing-administrator session and no document grant."""
    app = FastAPI()
    app.include_router(diagnostics.router)

    @app.middleware("http")
    async def session(request, next_handler):
        request.state.principal = SimpleNamespace(is_indexing_administrator=True, roles=frozenset())
        return await next_handler(request)

    with TestClient(app, base_url="https://console.example") as browser:
        browser.cookies.set("rokorag_console_session", "admin-session")
        yield browser


def test_search_is_default_and_file_lookup_is_separate(client):
    """GIVEN the dashboard destination WHEN opened THEN it offers a blank content query and a file lookup tab."""
    response = client.get(diagnostics.URL)
    assert response.status_code == 200
    assert 'aria-current="page">Search indexed content' in response.text
    assert 'href="/admin/index-diagnostics/files"' in response.text
    assert 'name="query"' in response.text
    assert response.headers["cache-control"] == "no-store"


def test_query_without_document_grant(client, monkeypatch):
    """GIVEN a Personal Console session alone WHEN searching THEN the first submission can display a passage."""
    monkeypatch.setattr(diagnostics, "_post_chat", lambda *args, **kw: (200, {"results": [{
        "source": {"name": "policy.txt", "path": "policy.txt"}, "text": "refunds accepted"}]}))
    response = client.post(diagnostics.URL, data={"query": "refund policy"})
    assert "refunds accepted" in response.text
    assert "Sign in for document access" not in response.text


@pytest.mark.parametrize("query", [" ", "x" * 4001])
def test_invalid_query(client, query):
    """GIVEN an empty or oversized query WHEN submitted THEN the form explains its input limits."""
    assert "between 1 and 4,000" in client.post(diagnostics.URL, data={"query": query}).text


@pytest.mark.parametrize(("status", "payload", "message"), [
    (200, {"results": []}, "No matching passages"),
    (200, {"results": [{"source": {"name": "rules.txt", "path": "hr/rules.txt"}, "text": "Authorized passage"}]}, "Authorized passage"),
    (401, {}, "Sign in for document access"),
    (403, {}, "could not verify your indexing administrator session"),
    (409, {}, "search index is not ready"),
    (503, {"detail": "Native file access checks are unavailable"}, "Native file access checks are unavailable"),
    (503, {}, "Search is unavailable"),
])
def test_search_outcomes(client, monkeypatch, status, payload, message):
    """GIVEN a document grant WHEN the backend answers THEN results, expiration and dependency failures are distinct."""
    cookie = "__Host-rokorag_diagnostics_" + hashlib.sha256(b"admin-session").hexdigest()
    client.cookies.set(cookie, "native-session")
    monkeypatch.setattr(diagnostics, "_post_chat", lambda *args, **kwargs: (status, payload))
    response = client.post(diagnostics.URL, data={"query": "rules"})
    assert message in response.text
    assert 'value="rules"' in response.text
    assert "native-session" not in response.text


@pytest.mark.parametrize("mode", ["native_single_user", "entra"])
def test_diagnostic_search_filters_ranked_passages(monkeypatch, mode):
    """GIVEN two matching files WHEN Native denies the top hit THEN only the readable excerpt and path reach the Console."""
    from unittest.mock import MagicMock
    from uuid import uuid4
    from app.api.routes import search as api
    from app.schemas.search import SearchRequest
    from rokorag.native.v1 import file_authorization_pb2 as pb

    monkeypatch.setenv("MCP_IDENTITY_MODE", mode)
    profile = {"route_type": "local_fastembed", "model_reference": "fixture", "vector_dimensions": 3}
    source = str(uuid4())
    rows = [(uuid4(), uuid4(), 0, "private text", "private.txt", "private.txt", .1),
            (uuid4(), uuid4(), 0, "readable text", "public.txt", "public.txt", .2)]
    database = MagicMock()
    database.return_value.__enter__.return_value.execute.return_value.fetchone.return_value = (uuid4(), profile)
    monkeypatch.setattr("app.services.search_service.psycopg.connect", database)
    monkeypatch.setattr("shared.search_indexes.available", lambda *_: (False, "fixture"))
    monkeypatch.setattr("shared.search_indexes.enqueue_timing", lambda *_: None)
    monkeypatch.setattr("app.services.index_version_service.validate_profile", lambda value: value)
    monkeypatch.setattr("app.services.search_service.query_vector", lambda *_: [1, 0, 0])
    monkeypatch.setattr("app.services.search_candidates.candidates", lambda *_: rows)
    monkeypatch.setattr("app.services.native_file_service.split_native_path", lambda path: (source, path))
    monkeypatch.setattr(api, "browser", lambda operation, session: {"active": session == "document-grant"})
    auth = api.DocumentSearchAuthorization()
    auth.authorization_stub = MagicMock()
    auth.authorization_stub.AuthorizeChatBatch.return_value = pb.AuthorizeBatchResponse(decisions=[
        pb.AuthorizationDecision(item_id="0", result=pb.AUTHORIZATION_RESULT_DENY),
        pb.AuthorizationDecision(item_id="1", result=pb.AUTHORIZATION_RESULT_ALLOW)])
    monkeypatch.setattr(api, "DocumentSearchAuthorization", lambda: auth)
    observe = MagicMock()
    monkeypatch.setattr("shared.chat_setup.observe", observe)

    def native_decisions(service, method, suffix, payload):
        assert suffix == "/documents/diagnostic-access"
        return {"decisions": [f["path"] == "public.txt" for f in payload["files"]]}

    monkeypatch.setattr(api.NativeStorageService, "_exchange", native_decisions)
    token = "document-grant" if mode == "entra" else ""
    result = api.diagnostic_search(SearchRequest(query="policy"), token)
    assert [(item["text"], item["source"]["path"]) for item in result["results"]] == [("readable text", "public.txt")]
    assert "private" not in str(result)
    if mode == "entra":
        assert auth.authorization_stub.AuthorizeChatBatch.call_args.args[0].provider == "documents"
    else:
        auth.authorization_stub.AuthorizeChatBatch.assert_not_called()
    observe.assert_not_called()


@pytest.mark.parametrize("saved_destination", ["/", "/admin/index-checker"])
def test_installer_first_login_reaches_onboarding(monkeypatch, saved_destination):
    """GIVEN a new local install WHEN a browser signs in and requests its icon THEN the first login reaches onboarding."""
    from dataclasses import replace
    from unittest.mock import AsyncMock, Mock
    from console import main
    from console.services.identity_bootstrap_service import IdentityBootstrapState
    from console.services.oidc_auth_service import LoginStart, LoginResult, Principal
    from shared.permissions import APPLICATION_ROLES

    pending = IdentityBootstrapState(status="awaiting_login_verification", identity_mode="local")
    bootstrap = Mock()
    bootstrap.get_state.return_value = pending
    def complete(subject):
        """Persist the verified first login in this installation fixture."""
        bootstrap.get_state.return_value = replace(pending, status="complete", initial_identity_subject=subject)
        return bootstrap.get_state.return_value
    bootstrap.complete_after_verified_administrator.side_effect = complete
    auth = Mock()
    admin = Principal("first", "administrator", None, APPLICATION_ROLES, "https://identity.example",
                      "fbe4ea86-8d46-4bec-93f2-85eb7250dc6b")
    auth.begin_login.return_value = LoginStart("https://identity.example/login", "transaction")
    auth.complete_login.return_value = LoginResult(admin, "session", "csrf", saved_destination)
    auth.authenticate.side_effect = lambda token: admin if token == "session" else None
    monkeypatch.setattr(main, "identity_bootstrap_service", lambda: bootstrap)
    monkeypatch.setattr(main, "oidc_auth_service", lambda: auth)
    monkeypatch.setattr(main, "record_audit", AsyncMock())
    monkeypatch.setattr(main, "console_public_url", lambda: "https://console.example")
    monkeypatch.setattr(main, "read_state", lambda: ("embedding", 1, {}))
    monkeypatch.setattr(main.first_index, "read_state", main.read_state)
    monkeypatch.setattr(main.first_index, "_context", lambda *_: {})

    with TestClient(main.app, base_url="https://console.example") as browser:
        assert 'href="/auth/login"' in browser.get("/").text
        login = browser.get("/auth/login", follow_redirects=False)
        assert login.headers["location"] == "https://identity.example/login"
        icon = browser.get("/favicon.ico", follow_redirects=False)
        assert icon.status_code == 204 and "set-cookie" not in icon.headers
        result = browser.get("/auth/callback?state=fixture&code=fixture")
        assert result.status_code == 200
        assert result.url.path == "/admin/first-index"
        assert "First indexing setup" in result.text


@pytest.mark.parametrize("mode", [None, "unexpected", "entra"])
def test_missing_identity_cannot_fall_back_to_service_account(monkeypatch, mode):
    """GIVEN no valid Personal configuration WHEN a grantless query arrives THEN the backend releases no content."""
    from fastapi import HTTPException
    from app.api.routes.search import diagnostic_search
    from app.schemas.search import SearchRequest
    if mode is None:
        monkeypatch.delenv("MCP_IDENTITY_MODE", raising=False)
    else:
        monkeypatch.setenv("MCP_IDENTITY_MODE", mode)
    with pytest.raises(HTTPException) as caught:
        diagnostic_search(SearchRequest(query="policy"), "")
    assert caught.value.status_code == (401 if mode == "entra" else 503)
