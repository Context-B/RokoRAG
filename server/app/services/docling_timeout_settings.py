# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Runtime socket timeout for Docling conversion requests."""

import psycopg

from app.core.config import settings


SETTING_KEY = 'docling_timeout_seconds'
MIN_TIMEOUT_SECONDS = 30
MAX_TIMEOUT_SECONDS = 3600


class DoclingTimeoutSettings:
    def __init__(self, database_url: str | None = None):
        self.database_url = database_url or settings.database_url

    def effective(self) -> int:
        with psycopg.connect(self.database_url) as connection:
            row = connection.execute(
                'SELECT setting_value FROM admin.settings WHERE setting_key = %s',
                (SETTING_KEY,),
            ).fetchone()
        if row is None:
            return settings.docling_timeout_seconds
        try:
            value = int(row[0])
        except (TypeError, ValueError) as exc:
            raise ValueError('Invalid saved Docling timeout.') from exc
        self.validate(value)
        return value

    @staticmethod
    def validate(value: int) -> None:
        if type(value) is not int or not MIN_TIMEOUT_SECONDS <= value <= MAX_TIMEOUT_SECONDS:
            raise ValueError('Docling timeout must be between 30 and 3600 seconds.')
