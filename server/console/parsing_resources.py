# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Read the Docling resources supplied to the console at deployment."""

import os
from dataclasses import dataclass
from collections.abc import Mapping


@dataclass(frozen=True)
class ParsingResources:
    gpu_uuid: str
    replicas: int
    workers: int

    @property
    def capacity(self) -> int:
        return self.replicas * self.workers


def parsing_resources(environment: Mapping[str, str] | None = None) -> ParsingResources:
    values = os.environ if environment is None else environment
    try:
        gpu_uuid = values['ROKORAG_PARSING_GPU_UUID'].strip()
        replicas = int(values['ROKORAG_PARSING_REPLICAS'])
        workers = int(values['ROKORAG_PARSING_WORKERS'])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError('Parsing deployment settings are missing or invalid. Redeploy the application.') from exc
    if not 1 <= replicas <= 64 or not 1 <= workers <= 4 or replicas * workers > 64:
        raise ValueError('Parsing deployment settings are invalid. Redeploy the application.')
    return ParsingResources(gpu_uuid=gpu_uuid, replicas=replicas, workers=workers)
