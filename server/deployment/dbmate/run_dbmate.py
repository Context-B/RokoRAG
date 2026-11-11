# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import argparse
import subprocess
import sys
import tomllib
from pathlib import Path


MANIFEST_PATH = Path("/sql/dbmate.toml")


def main() -> int:
    parser = argparse.ArgumentParser(description="Run dbmate migrations for RokoRAG service schemas.")
    parser.add_argument("command", choices=("up", "status"), nargs="?", default="up")
    args = parser.parse_args()

    with MANIFEST_PATH.open("rb") as file:
        manifest = tomllib.load(file)

    for service in manifest["services"]:
        print(f"dbmate {args.command} {service['name']}", flush=True)
        result = subprocess.run(
            [
                "dbmate",
                "--no-dump-schema",
                "--migrations-dir",
                service["migrations_dir"],
                "--migrations-table",
                service["migrations_table"],
                args.command,
            ],
            check=False,
        )
        if result.returncode != 0:
            return result.returncode

    return 0


if __name__ == "__main__":
    sys.exit(main())
