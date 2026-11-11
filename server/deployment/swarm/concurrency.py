# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Bound stage concurrency to the available file pipelines."""
KEYS = ('PARSING_CONCURRENCY', 'EMBEDDING_CONCURRENCY')
from scripts.deployment.workflow import ConsoleUI


def replica_layout(processors):
    """Preserve total capacity with uniform replicas of at most four workers."""
    total = int(processors)
    workers = next(n for n in range(4, 0, -1) if total % n == 0)
    return total // workers, workers


def validate(settings):
    pipelines = settings.get('PIPELINE_QUEUE_COUNT', '4')
    if pipelines not in {str(n) for n in range(4, 65)}:
        raise ValueError('PIPELINE_QUEUE_COUNT must be between 4 and 64.')
    limit = int(pipelines)
    for key in KEYS:
        if settings.get(key, '1') not in {str(n) for n in range(1, limit + 1)}:
            raise ValueError(f'{key} must be between 1 and {limit} (available file pipelines).')


def configure(settings):
    selected = dict(settings)
    for key, label, minimum in (
        ('PIPELINE_QUEUE_COUNT', 'File pipelines', 4),
        ('PARSING_CONCURRENCY', 'Concurrent parsing conversions', 1),
        ('EMBEDDING_CONCURRENCY', 'Concurrent embedding requests', 1),
    ):
        limit = 64 if key == 'PIPELINE_QUEUE_COUNT' else int(selected['PIPELINE_QUEUE_COUNT'])
        default = str(max(minimum, min(limit, int(settings.get(key, str(minimum))))))
        while True:
            answer = ConsoleUI().text(f'{label} ({minimum}–{limit}) [{default}]: ').strip() or default
            if answer in {str(n) for n in range(minimum, limit + 1)}:
                selected[key] = answer
                break
            print(f'Enter a whole number from {minimum} to {limit}.')
    for key, label in zip(KEYS, ('Docling', 'FastEmbed')):
        replicas, workers = replica_layout(selected[key])
        print(f'{label}: {replicas} replicas × {workers} workers = {selected[key]} processors.')
    return selected
