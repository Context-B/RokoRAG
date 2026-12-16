"""Wrap FastAPI admin mutations with session checks and Native audit submissions.

AuditedAdminRoute and AuditedIdentityRoute run authorization before calling
handlers. Audit failures may produce HTTP errors or sanitized service logs.
"""
from functools import partial
from fastapi import HTTPException, Request
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool
from app.services.console_storage_authorization import require_storage_administrator, require_chat_administrator
from shared.audit_operations import record
from shared.native_audit import NativeAuditError
from uuid import UUID


class AuditedAdminRoute(APIRoute):
    """Guard admin requests and their outcomes, including failed handlers."""

    def get_route_handler(self):
        """Return a request handler with fallback restricted to known job routes."""
        handler = super().get_route_handler()
        # Use the registered endpoint name, never a path or action supplied by the user.
        submit = partial(record, route_name=self.name)

        async def handle(request: Request):
            authorize = (require_chat_administrator if isinstance(self, AuditedIdentityRoute)
                         or self.path.startswith('/indexing/docling/') else require_storage_administrator)
            context = await run_in_threadpool(authorize, request)
            if request.method in {'GET', 'HEAD', 'OPTIONS'}:
                return await handler(request)
            action = ('index.request' if self.path.startswith('/indexing') else
                      'storage.settings' if self.path.startswith('/crawl') else 'identity.settings')
            command = request.path_params.get('operation', '')
            if action == 'identity.settings':
                try:
                    body = await request.json()
                    command = body.get('operation', command) if isinstance(body, dict) else command
                except ValueError:
                    pass
                if command in {'status', 'list'}:
                    return await handler(request)
            recovery = '/revoke' in self.path or command == 'revoke' or self.path.endswith('/cancel')
            target = self.name
            for key, value in request.path_params.items():
                if key.endswith('_id'):
                    try:
                        target += ':' + str(UUID(str(value)))
                    except ValueError:
                        pass
            target = target[:128]
            try:
                await submit(context, action, 'attempt', 'REQUESTED', target, required=not recovery)
            except NativeAuditError as error:
                raise HTTPException(503, str(error)) from None
            try:
                response = await handler(request)
            except NativeAuditError as error:
                await submit(context, action, 'failed', 'OPERATION_DID_NOT_COMPLETE', target, required=False)
                raise HTTPException(503, str(error)) from None
            except Exception:
                await submit(context, action, 'failed', 'OPERATION_DID_NOT_COMPLETE', target, required=False)
                raise
            if response.status_code >= 400:
                await submit(context, action, 'failed', 'REQUEST_REJECTED', target, required=False)
                return response
            try:
                await submit(context, action, 'succeeded', 'COMPLETED', target, required=not recovery)
            except NativeAuditError:
                raise HTTPException(503, 'The request completed, but its audit outcome could not be confirmed. '
                                    'Inspect the result before retrying.') from None
            return response

        return handle


class AuditedIdentityRoute(AuditedAdminRoute):
    """Apply admin auditing only to identity endpoints requiring an administrator."""

    def get_route_handler(self):
        """Return a protected or public handler according to FastAPI dependencies."""
        # Public login/token endpoints keep their existing authentication flow.
        if any(d.call in {require_chat_administrator, require_storage_administrator}
               for d in self.dependant.dependencies):
            return super().get_route_handler()
        return APIRoute.get_route_handler(self)
