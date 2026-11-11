# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

from collections.abc import Mapping
import json
from pathlib import Path
import tomllib


class StructuredTextParserService:
    def parse(self, file_path: str) -> str:
        path = Path(file_path)
        suffix = path.suffix.lower()

        if suffix == ".toml":
            return self._parse_toml(path)

        if suffix == ".json":
            return self._parse_json(path)

        if suffix in {".yaml", ".yml"}:
            return self._parse_yaml_like(path)

        return path.read_text(encoding="utf-8", errors="ignore")

    def _parse_toml(self, path: Path) -> str:
        data = tomllib.loads(path.read_text(encoding="utf-8", errors="ignore"))
        lines: list[str] = []
        self._flatten_mapping(data, lines)
        return "\n".join(lines)

    def _parse_json(self, path: Path) -> str:
        data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
        lines: list[str] = []
        self._flatten_mapping(data, lines)
        return "\n".join(lines)

    def _parse_yaml_like(self, path: Path) -> str:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        flattened: list[str] = []
        key_stack: list[tuple[int, str]] = []

        for raw_line in lines:
            stripped = raw_line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if ":" not in stripped:
                flattened.append(stripped)
                continue

            indent = len(raw_line) - len(raw_line.lstrip(" "))
            key, value = stripped.split(":", 1)
            key = key.strip()
            value = value.strip()

            while key_stack and key_stack[-1][0] >= indent:
                key_stack.pop()

            key_stack.append((indent, key))
            dotted_key = ".".join(part for _, part in key_stack)

            if value:
                flattened.append(f"{dotted_key} = {value}")
            else:
                flattened.append(f"[{dotted_key}]")

        return "\n".join(flattened)

    def _flatten_mapping(self, value: object, lines: list[str], prefix: str = "") -> None:
        if isinstance(value, Mapping):
            for key, child in value.items():
                next_prefix = f"{prefix}.{key}" if prefix else str(key)
                self._flatten_mapping(child, lines, next_prefix)
            return

        if isinstance(value, list):
            for index, child in enumerate(value):
                next_prefix = f"{prefix}[{index}]"
                self._flatten_mapping(child, lines, next_prefix)
            return

        lines.append(f"{prefix} = {value!r}")
