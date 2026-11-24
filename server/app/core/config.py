"""Load application Settings from local TOML, environment, and parser overrides."""
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import os
from pathlib import Path
from dataclasses import dataclass, field, replace
import tomllib

from app.core.parsers import validate_parser_name
from shared.bifrost_settings import environment_value
from shared.docling_config import load_docling_overrides


@dataclass(frozen=True)
class Settings:
    app_name: str = "RokoRAG"
    app_version: str = "0.1.0"
    environment: str = "development"
    file_type_extension_routes: dict[str, list[str]] = field(default_factory=dict)
    docling_convert_endpoint: str = "/v1/convert/source"
    docling_pipeline: str = "standard"
    docling_chunker: str = "hierarchical"
    docling_do_ocr: bool = True
    docling_ocr_engine: str = "auto"
    docling_empty_pdf_ocr_fallback: bool = True
    docling_force_ocr: bool = False
    docling_ocr_lang: str = "en"
    docling_table_mode: str = "fast"
    docling_timeout_seconds: int = 300
    database_url: str = "postgresql://rokorag:rokorag@localhost:5433/rokorag"
    docling_url: str = "http://localhost:8085"
    signoz_url: str = "http://localhost:3301"
    bifrost_url: str = "http://localhost:11400"
    fastembed_url: str = "http://localhost:18020"
    bifrost_master_key: str = "change-me"
    docling_enabled: bool = True


def load_settings(config_path: str | os.PathLike[str] = "rokorag.local.toml") -> Settings:
    settings = Settings()
    path = Path(config_path)

    if path.exists():
        with path.open("rb") as f:
            config = tomllib.load(f)

        app_config = config.get("app", {})
        service_config = config.get("services", {})
        file_types_config = config.get("file_types", {})
        docling_config = config.get("docling", {})
        extension_routes = file_types_config.get("extension_routes", {})
        legacy_extension_map = file_types_config.get("extension_map", {})

        normalized_routes: dict[str, list[str]] = {}
        for extension, parsers in extension_routes.items():
            if isinstance(parsers, str):
                normalized_routes[extension] = [validate_parser_name(parsers)]
            else:
                normalized_routes[extension] = [
                    validate_parser_name(str(parser)) for parser in parsers
                ]

        for extension, parser_name in legacy_extension_map.items():
            normalized_routes.setdefault(
                extension, [validate_parser_name(str(parser_name))]
            )

        settings = Settings(
            app_name=app_config.get("name", settings.app_name),
            app_version=settings.app_version,
            environment=app_config.get("environment", settings.environment),
            file_type_extension_routes=normalized_routes,
            docling_convert_endpoint=docling_config.get("convert_endpoint", settings.docling_convert_endpoint),
            docling_pipeline=docling_config.get("pipeline", settings.docling_pipeline),
            docling_chunker=docling_config.get("chunker", settings.docling_chunker),
            docling_do_ocr=docling_config.get("do_ocr", settings.docling_do_ocr),
            docling_force_ocr=docling_config.get("force_ocr", settings.docling_force_ocr),
            docling_ocr_lang=docling_config.get("ocr_lang", settings.docling_ocr_lang),
            docling_table_mode=docling_config.get("table_mode", settings.docling_table_mode),
            docling_timeout_seconds=docling_config.get("timeout_seconds", settings.docling_timeout_seconds),
            database_url=service_config.get("database_url", settings.database_url),
            docling_url=service_config.get("docling_url", settings.docling_url),
            signoz_url=service_config.get("signoz_url", settings.signoz_url),
            bifrost_url=service_config.get("bifrost_url", service_config.get("litellm_url", settings.bifrost_url)),
            fastembed_url=service_config.get("fastembed_url", settings.fastembed_url),
            bifrost_master_key=settings.bifrost_master_key,
            docling_enabled=True,
        )

    settings = Settings(
        app_name=os.getenv("APP_NAME", settings.app_name),
        app_version=os.getenv("APP_VERSION", settings.app_version),
        environment=os.getenv("APP_ENV", settings.environment),
        file_type_extension_routes=settings.file_type_extension_routes,
        docling_convert_endpoint=os.getenv("DOCLING_CONVERT_ENDPOINT", settings.docling_convert_endpoint),
        docling_pipeline=os.getenv("DOCLING_PIPELINE", settings.docling_pipeline),
        docling_chunker=os.getenv("DOCLING_CHUNKER", settings.docling_chunker),
        docling_do_ocr=os.getenv("DOCLING_DO_OCR", str(settings.docling_do_ocr)).lower() == "true",
        docling_force_ocr=os.getenv("DOCLING_FORCE_OCR", str(settings.docling_force_ocr)).lower() == "true",
        docling_ocr_lang=os.getenv("DOCLING_OCR_LANG", settings.docling_ocr_lang),
        docling_table_mode=os.getenv("DOCLING_TABLE_MODE", settings.docling_table_mode),
        docling_timeout_seconds=int(os.getenv("DOCLING_TIMEOUT_SECONDS", str(settings.docling_timeout_seconds))),
        database_url=os.getenv("DATABASE_URL", settings.database_url),
        docling_url=os.getenv("DOCLING_URL", settings.docling_url),
        signoz_url=os.getenv("SIGNOZ_URL", settings.signoz_url),
        bifrost_url=environment_value("BIFROST_URL", settings.bifrost_url),
        fastembed_url=os.getenv("FASTEMBED_URL", settings.fastembed_url),
        bifrost_master_key=environment_value("BIFROST_MASTER_KEY", settings.bifrost_master_key),
        docling_enabled=os.getenv("DOCLING_ENABLED", str(settings.docling_enabled)).lower() == "true",
    )

    override_path = Path(os.environ.get('ROKORAG_DOCLING_CONFIG',
        Path(__file__).resolve().parents[2] / 'deployment/docling.toml'))
    if override_path.exists() or 'ROKORAG_DOCLING_CONFIG' in os.environ:
        settings = replace(settings, **load_docling_overrides(override_path))
    return settings


settings = load_settings()
