# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Validated, optional Docling overrides shared by installer and application."""
import tomllib
from pathlib import Path


def load_docling_overrides(path: Path) -> dict:
    options = tomllib.loads(path.read_text(encoding='utf-8'))
    choices = {
        'ocr_engine': {'auto', 'rapidocr', 'easyocr', 'tesseract'},
        'table_mode': {'fast', 'accurate'},
    }
    for key, value in options.items():
        if key in choices:
            valid = isinstance(value, str) and value in choices[key]
        elif key in {'do_ocr', 'force_ocr', 'empty_pdf_ocr_fallback'}:
            valid = type(value) is bool
        elif key == 'timeout_seconds':
            valid = type(value) is int and value > 0
        elif key == 'ocr_lang':
            valid = isinstance(value, str) and bool(value.strip())
        else:
            raise ValueError(f'Unknown Docling setting: {key}')
        if not valid:
            raise ValueError(f'Invalid Docling setting: {key}')
    return {'docling_' + key: value for key, value in options.items()}
