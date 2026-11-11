# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

from fastapi import APIRouter, Request, Response

from app.services.gateway_auth_service import GatewayAuthService


router = APIRouter(prefix="/gateway-auth", tags=["gateway-auth"])
gateway_auth = GatewayAuthService.from_environment()


@router.get("/{policy}", include_in_schema=False)
def authorize_gateway_request(policy: str, request: Request) -> Response:
    result = gateway_auth.authorize(policy, request.headers)
    return Response(status_code=result.status_code, headers=result.headers)
