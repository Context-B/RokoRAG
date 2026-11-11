# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

from dataclasses import dataclass

from app.core.config import settings


@dataclass(slots=True)
class FileTypeCatalog:
    extension_routes: dict[str, list[str]]
    source: str = "local_toml"


class FileTypeCatalogService:
    def get_catalog(self) -> FileTypeCatalog:
        return FileTypeCatalog(extension_routes={extension: list(parsers) for extension, parsers in settings.file_type_extension_routes.items()})

    def resolve_parser_candidates(self, file_path: str) -> list[str]:
        catalog = self.get_catalog()
        normalized_path = file_path.lower()
        for extension in sorted(catalog.extension_routes, key=len, reverse=True):
            if normalized_path.endswith(extension.lower()):
                return list(catalog.extension_routes[extension])
        return []
