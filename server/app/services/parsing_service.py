# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from app.core.parsers import validate_parser_name
from app.dataservices.docling_parser_service import DoclingParserService
from app.services.structured_text_parser_service import StructuredTextParserService


@dataclass(slots=True)
class ParsedDocument:
    file_path: str
    content: str
    chunks: list[str] = field(default_factory=list)
    parser_name: str = "docling"
    success: bool = True
    error: str | None = None
    unsupported: bool = False


class ParsingService:
    def __init__(
        self,
        structured_text_parser_service: StructuredTextParserService | None = None,
        docling_parser_service: DoclingParserService | None = None,
    ) -> None:
        self.structured_text_parser_service = structured_text_parser_service or StructuredTextParserService()
        self.docling_parser_service = docling_parser_service or DoclingParserService()

    def parse(self, file_path: str, parser_name: str = "docling") -> ParsedDocument:
        parser_name = validate_parser_name(parser_name)
        path = Path(file_path)
        self._log(
            "info",
            "parse_started",
            file_path=str(path),
            parser=parser_name,
        )

        if not path.exists():
            self._log(
                "error",
                "parse_rejected",
                file_path=str(path),
                parser=parser_name,
                error="missing file",
            )
            return ParsedDocument(file_path=str(path), content="", parser_name=parser_name, success=False, error="missing file")

        if not path.is_file():
            self._log(
                "error",
                "parse_rejected",
                file_path=str(path),
                parser=parser_name,
                error="not a file",
            )
            return ParsedDocument(file_path=str(path), content="", parser_name=parser_name, success=False, error="not a file")

        try:
            if parser_name == "docling":
                docling_result = self.docling_parser_service.parse(str(path))
                return ParsedDocument(
                    file_path=docling_result.file_path,
                    content=docling_result.content,
                    chunks=docling_result.chunks,
                    parser_name=parser_name,
                    success=docling_result.success,
                    error=docling_result.error,
                    unsupported=docling_result.unsupported,
                )
            elif parser_name == "structured_text":
                content = self.structured_text_parser_service.parse(str(path))
            elif parser_name == "text":
                content = path.read_text(encoding="utf-8", errors="ignore")
            self._log(
                "info",
                "parse_completed",
                file_path=str(path),
                parser=parser_name,
            )
            return ParsedDocument(file_path=str(path), content=content, chunks=[], parser_name=parser_name)
        except OSError as exc:
            self._log(
                "error",
                "parse_failed",
                file_path=str(path),
                parser=parser_name,
                error=str(exc),
            )
            return ParsedDocument(
                file_path=str(path),
                content="",
                chunks=[],
                parser_name=parser_name,
                success=False,
                error=str(exc),
            )

    @staticmethod
    def _log(level: str, event: str, **details: object) -> None:
        print(
            json.dumps(
                {"level": level, "event": event, **details},
                ensure_ascii=False,
                default=str,
            ),
            flush=True,
        )
