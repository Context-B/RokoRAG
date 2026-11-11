# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from app.dataservices.docling_api_client import DoclingApiClient


@dataclass(slots=True)
class DoclingParseResult:
    file_path: str
    content: str
    chunks: list[str]
    raw_response: str = ""
    success: bool = True
    error: str | None = None
    unsupported: bool = False


class DoclingParserService:
    def __init__(self) -> None:
        self.api_client = DoclingApiClient()

    def parse(self, file_path: str) -> DoclingParseResult:
        canonical_path = Path(file_path)
        convert_response = self.api_client.convert_source(str(canonical_path))

        chunks = self._extract_chunks(convert_response.parsed)
        content = "\n\n".join(chunks) if chunks else convert_response.body
        succeeded = convert_response.status == 200
        print(
            json.dumps(
                {
                    "level": "info" if succeeded else "error",
                    "event": "docling_parse_completed" if succeeded else "docling_parse_failed",
                    "file_path": str(canonical_path),
                    "status": convert_response.status,
                    "chunk_count": len(chunks),
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        return DoclingParseResult(
            file_path=str(canonical_path),
            content=content,
            chunks=chunks,
            raw_response=convert_response.body,
            success=succeeded,
            error=None if succeeded else convert_response.body,
            unsupported=convert_response.unsupported or convert_response.status == 415,
        )

    @staticmethod
    def _extract_chunks(parsed: object | None) -> list[str]:
        if parsed is None:
            return []

        if isinstance(parsed, dict):
            for key in ("chunks", "chunked", "results", "items"):
                value = parsed.get(key)
                if isinstance(value, list):
                    chunks: list[str] = []
                    for item in value:
                        if isinstance(item, str):
                            chunks.append(item)
                        elif isinstance(item, dict):
                            chunks.append(
                                str(
                                    item.get("text")
                                    or item.get("content")
                                    or item.get("chunk")
                                    or item
                                )
                            )
                        else:
                            chunks.append(str(item))
                    return chunks

            if isinstance(parsed.get("text"), str):
                return [parsed["text"]]
            if isinstance(parsed.get("content"), str):
                return [parsed["content"]]

        if isinstance(parsed, list):
            return [str(item) for item in parsed]

        return [str(parsed)]
