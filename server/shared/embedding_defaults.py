# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Default request batch sizes by embedding route."""

DEFAULT_LOCAL_EMBEDDING_BATCH_SIZE = 8
DEFAULT_CLOUD_EMBEDDING_BATCH_SIZE = 64


def default_embedding_batch_size(route_type: str) -> int:
    return (DEFAULT_LOCAL_EMBEDDING_BATCH_SIZE if route_type == "local_fastembed"
            else DEFAULT_CLOUD_EMBEDDING_BATCH_SIZE)
