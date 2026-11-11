# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Run the local development API from the repository's configured environment."""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.main import app


if __name__ == "__main__":
    import uvicorn

    os.chdir(ROOT)
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=True)
