# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Live, installation-wide Docling enrichment choices."""

import os

import psycopg

from app.core.config import settings


OPTIONS = ('code', 'formula')
KEY_PREFIX = 'docling_enrichment_'


class DoclingEnrichmentSettings:
    def __init__(self, database_url: str | None = None):
        self.database_url = database_url or settings.database_url

    @staticmethod
    def gpu_available() -> bool:
        return bool(os.environ.get('ROKORAG_PARSING_GPU_UUID', '').strip())

    def choices(self) -> dict[str, bool]:
        with psycopg.connect(self.database_url) as connection:
            rows = connection.execute(
                'SELECT setting_key, setting_value FROM admin.settings WHERE setting_key = ANY(%s)',
                ([KEY_PREFIX + name for name in OPTIONS],),
            ).fetchall()
        result = dict.fromkeys(OPTIONS, False)
        for key, value in rows:
            if value not in {'true', 'false'}:
                raise ValueError(f'Invalid saved Docling enrichment setting: {key}.')
            result[key.removeprefix(KEY_PREFIX)] = value == 'true'
        return result

    def effective(self) -> dict[str, bool]:
        choices = self.choices()
        return choices if self.gpu_available() else dict.fromkeys(OPTIONS, False)

    def save(self, choices: dict[str, bool]) -> None:
        if set(choices) != set(OPTIONS) or any(type(value) is not bool for value in choices.values()):
            raise ValueError('All Docling enrichment choices must be booleans.')
        if any(choices.values()) and not self.gpu_available():
            raise ValueError('Assign a GPU to Docling and redeploy before enabling enrichments.')
        with psycopg.connect(self.database_url) as connection:
            for name in OPTIONS:
                connection.execute(
                    'INSERT INTO admin.settings (setting_key, setting_value) VALUES (%s, %s) '
                    'ON CONFLICT (setting_key) DO UPDATE SET setting_value = EXCLUDED.setting_value, updated_at = now()',
                    (KEY_PREFIX + name, 'true' if choices[name] else 'false'),
                )
