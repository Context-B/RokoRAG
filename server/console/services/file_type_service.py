"""Supply watched-folder forms with patterns for the deployed parsing services.

supported_include_patterns reads the worker route configuration and the process
environment to build the list offered by the add and edit dialogs.
"""
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from pathlib import Path
import tomllib
from shared.docling_audio import AUDIO_EXTENSIONS, audio_enabled


def supported_include_patterns(config_path: str | Path = "rokorag.local.toml") -> list[str]:
    """Return sorted include globs from a TOML path, retaining usable fallback routes."""
    with Path(config_path).open("rb") as config_file:
        file_types = tomllib.load(config_file).get("file_types", {})
    routes = dict(file_types.get("extension_map", {}))
    routes.update(file_types.get("extension_routes", {}))
    transcription = audio_enabled()
    patterns = []
    for extension, parsers in sorted(routes.items()):
        if isinstance(parsers, str):
            parsers = [parsers]
        if not transcription and extension.lower().endswith(tuple(AUDIO_EXTENSIONS)):
            parsers = [parser for parser in parsers if parser.strip() != "docling"]
        if parsers:
            patterns.append("*" + extension)
    return patterns
