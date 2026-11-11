# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

ARG PYTHON_IMAGE=python:3.13-slim@sha256:ffb752e139c0a19692a43af8d8523b274222dd68eebad5d583b45c2201c6e30a
FROM ${PYTHON_IMAGE}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:${PATH}"

WORKDIR /app

ENV TIKTOKEN_CACHE_DIR=/opt/rokorag-tokenizers

COPY pyproject.toml uv.lock ./
RUN pip install --no-cache-dir uv==0.8.17 \
    && uv sync --frozen --no-dev --no-install-project

COPY app ./app
COPY rokorag ./rokorag
RUN python -c "import tiktoken; tiktoken.get_encoding('cl100k_base')"
COPY shared ./shared
COPY scripts/search_index_diagnostics.py ./scripts/search_index_diagnostics.py
COPY rokorag.local.toml ./rokorag.local.toml
COPY deployment/indexing.json ./deployment/indexing.json

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
