# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import importlib
import io
import os
import runpy
import sys
import time
from pathlib import Path

# Support launching from scripts/ while resolving application modules in /app.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def connect_to_pycharm() -> None:
    pydevd_pycharm = importlib.import_module("pydevd_pycharm")
    host = os.environ.get("PYCHARM_DEBUG_HOST", "host.docker.internal")
    port = int(os.environ["PYCHARM_DEBUG_PORT"])
    retry_seconds = float(os.environ.get("PYCHARM_DEBUG_RETRY_SECONDS", "1"))
    wait_for_server = os.environ.get("PYCHARM_DEBUG_WAIT_FOR_SERVER", "true").lower() in {
        "1",
        "true",
        "yes",
        "on",
    }

    action = "Waiting for" if wait_for_server else "Trying"
    print(f"{action} PyCharm Python Debug Server at {host}:{port}...", flush=True)
    while True:
        previous_stderr = sys.stderr
        connection_errors = io.StringIO()
        sys.stderr = connection_errors
        try:
            pydevd_pycharm.settrace(
                host,
                port=port,
                stdout_to_server=True,
                stderr_to_server=True,
                suspend=False,
            )
            return
        except (ConnectionRefusedError, ConnectionResetError, TimeoutError, OSError):
            sys.stderr = previous_stderr
            if not wait_for_server:
                print(
                    "PyCharm Python Debug Server is unavailable; continuing without a debugger.",
                    flush=True,
                )
                return
            time.sleep(retry_seconds)
        except BaseException:
            sys.stderr = previous_stderr
            raise


def run_module() -> None:
    if len(sys.argv) < 2:
        raise SystemExit("Usage: pycharm_debug.py <module> [module arguments...]")

    module = sys.argv[1]
    sys.argv = [module, *sys.argv[2:]]
    runpy.run_module(module, run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    connect_to_pycharm()
    run_module()
