# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Read and save the Document Parsing tab as one setting group."""

import psycopg

from app.core.config import settings
from app.services.docling_enrichment_settings import DoclingEnrichmentSettings, KEY_PREFIX, OPTIONS
from app.services.docling_ocr_settings import SETTING_KEY
from app.services.docling_timeout_settings import DoclingTimeoutSettings, SETTING_KEY as TIMEOUT_KEY


class DoclingParsingSettings:
    def __init__(self, database_url: str | None = None):
        self.database_url = database_url or settings.database_url

    def get(self) -> dict[str, object]:
        keys = [SETTING_KEY, TIMEOUT_KEY, *(KEY_PREFIX + name for name in OPTIONS)]
        with psycopg.connect(self.database_url) as connection:
            rows = connection.execute(
                'SELECT setting_key, setting_value FROM admin.settings WHERE setting_key = ANY(%s)',
                (keys,),
            ).fetchall()
        result = {'ocr_enabled': settings.docling_do_ocr,
                  'timeout_seconds': settings.docling_timeout_seconds,
                  'choices': dict.fromkeys(OPTIONS, False),
                  'gpu_available': DoclingEnrichmentSettings.gpu_available()}
        for key, value in rows:
            if key == SETTING_KEY:
                if value not in {'true', 'false'}:
                    raise ValueError(f'Invalid saved Docling parsing setting: {key}.')
                result['ocr_enabled'] = value == 'true'
            elif key == TIMEOUT_KEY:
                try:
                    timeout = int(value)
                except (TypeError, ValueError) as exc:
                    raise ValueError('Invalid saved Docling timeout.') from exc
                DoclingTimeoutSettings.validate(timeout)
                result['timeout_seconds'] = timeout
            else:
                if value not in {'true', 'false'}:
                    raise ValueError(f'Invalid saved Docling parsing setting: {key}.')
                result['choices'][key.removeprefix(KEY_PREFIX)] = value == 'true'
        return result

    def save(self, ocr_enabled: bool, choices: dict[str, bool] | None, timeout_seconds: int) -> None:
        if type(ocr_enabled) is not bool:
            raise ValueError('OCR choice must be a boolean.')
        DoclingTimeoutSettings.validate(timeout_seconds)
        gpu_available = DoclingEnrichmentSettings.gpu_available()
        if gpu_available:
            if choices is None or set(choices) != set(OPTIONS) or any(
                type(value) is not bool for value in choices.values()
            ):
                raise ValueError('All enrichment choices must be booleans.')
        elif choices is not None:
            raise ValueError('Enrichment choices cannot be changed without an assigned GPU.')
        values = {SETTING_KEY: ocr_enabled, TIMEOUT_KEY: timeout_seconds}
        if choices is not None:
            values.update({KEY_PREFIX + name: choices[name] for name in OPTIONS})
        with psycopg.connect(self.database_url) as connection:
            for key, enabled in values.items():
                connection.execute(
                    'INSERT INTO admin.settings (setting_key, setting_value) VALUES (%s, %s) '
                    'ON CONFLICT (setting_key) DO UPDATE SET setting_value = EXCLUDED.setting_value, updated_at = now()',
                    (key, str(enabled).lower() if type(enabled) is bool else str(enabled)),
                )
