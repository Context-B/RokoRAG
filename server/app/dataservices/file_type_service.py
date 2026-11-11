# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

from app.dataservices.file_type_catalog_service import FileTypeCatalogService


class FileTypeService:
    def __init__(self, catalog_service: FileTypeCatalogService | None = None) -> None:
        self.catalog_service = catalog_service or FileTypeCatalogService()

    def get_parser_name(self, file_path: str) -> str:
        parser_name = self.catalog_service.resolve_parser_candidates(file_path)[0]
        print(f"Resolved parser '{parser_name}' for {file_path}.")
        return parser_name

    def get_parser_candidates(self, file_path: str) -> list[str]:
        parser_names = self.catalog_service.resolve_parser_candidates(file_path)
        print(f"Resolved parser candidates {parser_names} for {file_path}.")
        return parser_names
