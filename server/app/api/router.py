# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from fastapi import APIRouter

from app.api.routes.health import router as health_router
from app.api.routes.indexing import router as indexing_router
from app.api.routes.crawl import router as crawl_router
from app.api.routes.gateway_auth import router as gateway_auth_router


api_router = APIRouter()
api_router.include_router(health_router)
api_router.include_router(crawl_router)
api_router.include_router(indexing_router)
api_router.include_router(gateway_auth_router)

from app.api.routes.search import router as search_router
api_router.include_router(search_router)
from app.api.routes.chat_oauth import router as chat_oauth_router
api_router.include_router(chat_oauth_router)
from app.api.routes.documents import router as documents_router
api_router.include_router(documents_router)
from app.api.routes.source_browser import router as source_browser_router
api_router.include_router(source_browser_router)
