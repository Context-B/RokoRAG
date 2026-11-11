"""Backup UI placeholder while the physical backup workflow is implemented."""
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.templating import Jinja2Templates

router = APIRouter()
templates = Jinja2Templates(directory='console/templates')
MESSAGE = 'Replacement backups are not yet implemented. Databasus has been retired.'


@router.get('/services/backups')
async def open_backups(request: Request):
    return templates.TemplateResponse(request=request, name='admin/backups_unavailable.html',
        status_code=503, context={'error': MESSAGE}, headers={'Cache-Control': 'no-store'})


@router.get('/services/backups/status')
async def backup_status():
    return JSONResponse(dict(state='Unavailable', protected=False, reasons=[MESSAGE]),
                        status_code=503, headers={'Cache-Control': 'no-store'})


@router.post('/services/backups')
@router.post('/services/backups/key')
@router.post('/services/backups/key/verify')
async def unavailable():
    return PlainTextResponse(MESSAGE, status_code=503, headers={'Cache-Control': 'no-store'})


def authorize(request: Request):
    return PlainTextResponse(MESSAGE, status_code=503, headers={'Cache-Control': 'no-store'})
