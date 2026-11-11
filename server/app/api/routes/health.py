# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from fastapi import APIRouter


router = APIRouter(tags=["health"])


@router.get("/health")
def health_check() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/")
def root() -> dict[str, str]:
    return {"message": "RokoRAG API is running"}

