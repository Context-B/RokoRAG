# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from pathlib import Path
import tomllib


def supported_include_patterns(config_path: str | Path = "rokorag.local.toml") -> list[str]:
    """Read the same file-type configuration packaged with the indexing workers."""
    with Path(config_path).open("rb") as config_file:
        file_types = tomllib.load(config_file).get("file_types", {})
    routes = dict(file_types.get("extension_map", {}))
    routes.update(file_types.get("extension_routes", {}))
    return ["*" + extension for extension, parsers in sorted(routes.items()) if parsers]
