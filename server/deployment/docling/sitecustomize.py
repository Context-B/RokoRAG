# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Process-wide logging hygiene for the published Docling service image."""

from __future__ import annotations

import sys
import warnings
from typing import TextIO


def showwarning_single_line(
    message: Warning | str,
    category: type[Warning],
    filename: str,
    lineno: int,
    file: TextIO | None = None,
    line: str | None = None,
) -> None:
    """Write a Python warning as one Docker/Fluent Forward log record."""
    del line
    stream = file if file is not None else sys.stderr
    compact_message = " ".join(str(message).splitlines())
    stream.write(
        f"WARNING {filename}:{lineno}: {category.__name__}: {compact_message}\n"
    )


warnings.showwarning = showwarning_single_line
