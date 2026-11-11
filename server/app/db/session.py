# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from app.core.config import settings


def get_database_url() -> str:
    return settings.database_url

