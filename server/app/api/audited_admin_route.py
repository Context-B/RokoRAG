"""Audit protected internal API mutations after verifying the Console session."""
from fastapi import HTTPException, Request
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool
from app.services.console_storage_authorization import require_storage_administrator, require_chat_administrator
from shared.audit_operations import record
from shared.native_audit import NativeAuditError
from uuid import UUID


class AuditedAdminRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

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
                await record(context, action, 'attempt', 'REQUESTED', target, required=not recovery)
            except NativeAuditError as error:
                raise HTTPException(503, str(error)) from None
            try:
                response = await handler(request)
            except NativeAuditError as error:
                await record(context, action, 'failed', 'OPERATION_DID_NOT_COMPLETE', target, required=False)
                raise HTTPException(503, str(error)) from None
            except Exception:
                await record(context, action, 'failed', 'OPERATION_DID_NOT_COMPLETE', target, required=False)
                raise
            if response.status_code >= 400:
                await record(context, action, 'failed', 'REQUEST_REJECTED', target, required=False)
                return response
            try:
                await record(context, action, 'succeeded', 'COMPLETED', target, required=not recovery)
            except NativeAuditError:
                raise HTTPException(503, 'The request completed, but its audit outcome could not be confirmed. '
                                    'Inspect the result before retrying.') from None
            return response

        return handle


class AuditedIdentityRoute(AuditedAdminRoute):
    def get_route_handler(self):
        # Public login/token endpoints keep their existing authentication flow.
        if any(d.call in {require_chat_administrator, require_storage_administrator}
               for d in self.dependant.dependencies):
            return super().get_route_handler()
        return APIRoute.get_route_handler(self)
