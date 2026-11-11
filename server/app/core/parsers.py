# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations


SUPPORTED_PARSER_NAMES = frozenset({"docling", "structured_text", "text"})


class UnsupportedParserError(ValueError):
    """Raised when a file-type route names a parser that is not registered."""


class UnsupportedFileFormatError(ValueError):
    """All selected parsers explicitly rejected the file format."""


def validate_parser_name(parser_name: str) -> str:
    normalized = parser_name.strip()
    if normalized not in SUPPORTED_PARSER_NAMES:
        supported = ", ".join(sorted(SUPPORTED_PARSER_NAMES))
        raise UnsupportedParserError(
            f"Unsupported parser '{parser_name}'. Supported parsers: {supported}."
        )
    return normalized
