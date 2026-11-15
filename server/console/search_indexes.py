from shared.audit_operations import call as audit_call
"""Administrator search acceleration status and controls."""
import os
import psycopg
from fastapi import APIRouter, Request
from starlette.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from shared.search_indexes import SearchIndexes

router = APIRouter()
templates = Jinja2Templates(directory='console/templates')


@router.get('/admin/indexing/database-indexes')
def status(request: Request):
    try:
        data = SearchIndexes(os.environ['DATABASE_URL']).overview()
        error = ''
    except (psycopg.Error, KeyError):
        data, error = None, 'Database index status unavailable. Check database connectivity and migrations.'
    return templates.TemplateResponse(request=request, name='admin/partials/search_indexes.html',
        context={'database': data, 'error': error}, headers={'Cache-Control': 'no-store'})


@router.post('/admin/indexing/database-indexes')
async def configure(request: Request):
    import asyncio
    principal = getattr(request.state, 'principal', None)
    if not principal or not principal.is_indexing_administrator:
        return HTMLResponse('Administrator sign-in is required.', status_code=403)
    async with request.form() as form:
        service = SearchIndexes(os.environ['DATABASE_URL'])
        try:
            if form.get('action') == 'retry':
                await asyncio.to_thread(audit_call, request.state.audit_context, 'configuration.change', 'configure', lambda: service.retry(str(form.get('name', ''))))
            elif form.get('action') == 'mode':
                await asyncio.to_thread(audit_call, request.state.audit_context, 'configuration.change', 'configure', lambda: service.configure(form.get('exact') == 'on'))
            else:
                return HTMLResponse('Unknown database action.', status_code=400)
        except psycopg.Error:
            return HTMLResponse('Unable to save database settings. Retry when the database is available.', status_code=503)
    return await asyncio.to_thread(status, request)
