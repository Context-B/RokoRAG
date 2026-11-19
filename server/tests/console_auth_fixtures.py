"""Supply synthetic administrator identity for Console and API behavior tests.

Use administrator_session for Console middleware, add_audit_context for
standalone routers, and verified_api_session for API storage authorization.
For tests that assemble requests themselves, use administrator_principal,
administrator_session_row, and confirmed_native_audit as needed.

The helpers patch authentication, database access, and native audit submission
in process. They can also modify a test app's middleware or a client's headers.
They require no live identity provider, database, or native audit service.
"""
from types import SimpleNamespace
from contextlib import contextmanager
from hashlib import sha256
from unittest.mock import Mock, patch
from shared.audit_context import AuditContext


def administrator_principal():
    """Return a synthetic principal namespace with all three Console admin roles.

    The issuer, subject, and session ID are stable so requests can derive
    repeatable audit identities from the principal.
    """
    return SimpleNamespace(is_pipeline_administrator=True, is_indexing_administrator=True, is_identity_administrator=True, roles={'rokorag-pipeline-admin', 'rokorag-indexing-admin', 'rokorag-identity-admin'}, issuer='https://identity.test', subject='test-admin', audit_session_id='12345678-1234-1234-1234-123456789abc', username='test-admin')


def administrator_session():
    """Return a context manager that patches the Console OIDC service factory.

    Inside the patch, the service authenticates as the synthetic administrator
    and accepts CSRF validation. Use it when testing post-authentication behavior.
    """
    service = Mock()
    service.authenticate.return_value = administrator_principal()
    service.csrf_is_valid.return_value = True
    return patch('console.main.oidc_auth_service', return_value=service)


@contextmanager
def confirmed_native_audit():
    """Simulate accepted audit writes while exercising the caller's audit flow.

    Both submission methods return the event's own UUID as acknowledgement.
    The patches are removed when the context exits.
    """
    def confirm(**event):
        """Return the required event UUID as the native acknowledgement."""
        return event['event_uuid']

    with patch('shared.audit_operations.NativeAuditClient.submit_sync', side_effect=confirm), \
         patch('shared.audit_operations.NativeAuditClient.submit', side_effect=confirm):
        yield


def add_audit_context(app):
    """Register synthetic administrator audit middleware on a standalone test app.

    Pass the FastAPI app before its middleware stack is built. The middleware
    attaches an audit context to each request and simulates audit confirmation
    while the downstream handler runs. The helper returns None.
    """
    @app.middleware('http')
    async def audit_context(request, call_next):
        """Attach the audit identity and return the downstream HTTP response."""
        request.state.audit_context = AuditContext.from_principal(administrator_principal())
        with confirmed_native_audit():
            return await call_next(request)


def administrator_session_row(roles):
    """Return the six-field session lookup tuple expected by API authorization.

    The supplied roles occupy the first field so tests can vary authorization
    while keeping the CSRF digest, issuer, subject, username, and session ID fixed.
    """
    principal = administrator_principal()
    return (roles, sha256(b'csrf').hexdigest(), principal.issuer, principal.subject,
            principal.username, principal.audit_session_id)


@contextmanager
def verified_api_session(client):
    """Configure a TestClient to exercise API authorization with a valid session.

    Set matching session and CSRF headers, and yield while the session lookup
    and audit writes are patched. The patches end on exit. The headers persist
    on the supplied client.
    """
    principal = administrator_principal()
    client.headers.update({'X-RokoRAG-Console-Session': 'session', 'X-RokoRAG-Console-CSRF': 'csrf'})
    with patch('app.services.console_storage_authorization.psycopg.connect') as connect, confirmed_native_audit():
        connection = connect.return_value.__enter__.return_value
        connection.execute.return_value.fetchone.return_value = administrator_session_row(principal.roles)
        yield
