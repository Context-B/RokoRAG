"""Inspect or stop bulk indexing runs for Windows Setup using the installed API.

Setup executes this script inside the previous release's API container. main
reads approved (job ID, run number) pairs from stdin and emits active runs as
JSON. A stop locks the rows and reuses the installed cancellation service in
one PostgreSQL transaction. A new or resumed run requires fresh consent.
"""
import json
import sys

import psycopg

from app.core.config import settings
from app.services.bulk_index_job_service import BulkIndexJobService


def main(approved):
    """List active runs, or cancel them atomically when all match approved keys.

    None is a read-only review. An empty list authorizes no cancellations.
    Return outstanding runs as dictionaries for Setup's confirmation dialog.
    """
    with psycopg.connect(settings.database_url) as conn:
        if approved is not None:
            # Serialize admission and Resume while comparing the user's exact run numbers.
            conn.execute("LOCK TABLE indexing.bulk_index_jobs IN SHARE ROW EXCLUSIVE MODE")
        rows = conn.execute(
            "SELECT id, run_number, mode, roots, CASE "
            "WHEN provider_paused THEN 'paused' WHEN retry_after_at > now() THEN 'backoff' ELSE status END "
            "FROM indexing.bulk_index_jobs "
            "WHERE status IN ('queued','preparing','running','paused','backoff','cancel_requested') ORDER BY id"
        ).fetchall()
        runs = [dict(Key=f'{job}/{number}', Description=f'{", ".join(roots) or job} · {mode} · run {number} ({status})')
                for job, number, mode, roots, status in rows]
        if approved is None or not {run['Key'] for run in runs}.issubset(approved):
            return runs
        service = BulkIndexJobService(connection=conn)
        for job, *_ in rows:
            if service.cancel(job).status != 'cancelled':
                raise RuntimeError(f'Could not verify cancellation of indexing job {job}.')
        return []


if __name__ == '__main__':
    print(json.dumps(main(json.load(sys.stdin))))
