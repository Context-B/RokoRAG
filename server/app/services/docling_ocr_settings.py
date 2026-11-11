# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Persist the installation-wide Docling OCR choice."""

import psycopg

from app.core.config import settings


SETTING_KEY = "docling_do_ocr"


class DoclingOcrSettings:
    def __init__(self, database_url: str | None = None):
        self.database_url = database_url or settings.database_url

    def saved(self) -> bool | None:
        with psycopg.connect(self.database_url) as connection:
            row = connection.execute(
                "SELECT setting_value FROM admin.settings WHERE setting_key = %s",
                (SETTING_KEY,),
            ).fetchone()
        if row is None:
            return None
        if row[0] not in {"true", "false"}:
            raise ValueError("Invalid saved Docling OCR setting.")
        return row[0] == "true"

    def effective(self) -> bool:
        saved = self.saved()
        return settings.docling_do_ocr if saved is None else saved

    def save(self, enabled: bool) -> None:
        if type(enabled) is not bool:
            raise ValueError("OCR setting must be a boolean.")
        with psycopg.connect(self.database_url) as connection:
            connection.execute(
                "INSERT INTO admin.settings (setting_key, setting_value) VALUES (%s, %s) "
                "ON CONFLICT (setting_key) DO UPDATE SET setting_value = EXCLUDED.setting_value, updated_at = now()",
                (SETTING_KEY, "true" if enabled else "false"),
            )
