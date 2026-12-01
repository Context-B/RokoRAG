"""Submit the Windows administrator's post-restore sync choice to the indexer.

main runs in the API container with its database and queue configuration. It
reads eligible folder UUIDs from stdin and returns per-folder submission results.
"""
import json
import sys
from uuid import UUID, uuid5

from app.services.index_start_service import IndexStartError, start_index


def submit(restore_id, folders, start=start_index):
    """Return queued UUIDs and per-folder issues, preserving a stable job ID on retry."""
    queued, issues = [], []
    for folder in dict.fromkeys(UUID(value) for value in folders):
        try:
            job = start(folder, job_id=uuid5(restore_id, str(folder)))
            queued.append(str(job.job_id))
        except IndexStartError as error:
            issues.append(f"Sync for {folder}: {error}")
    return dict(queued=queued, issues=issues)


def main():
    """Consume the restore transaction UUID and verified folder list, then report queue outcomes."""
    request = json.load(sys.stdin)
    print(json.dumps(submit(UUID(request["id"]), request["folders"])))


if __name__ == "__main__":
    main()
