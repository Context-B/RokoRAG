"""Reconcile restored folder reservations in the unpublished Windows deployment.

Setup calls main inside the Console to inspect Native paths and accept the
administrator's sync choice. Folder identities and the export destination
are refreshed in PostgreSQL. The restore coordinator queues eligible IDs.
"""
from contextlib import closing
from pathlib import PureWindowsPath
import json
import os
import sys

import psycopg

from console.services import windows_export_service as exports


def readable_folder(source, path):
    """Verify list permission under the Native identity without comparing directory contents."""
    from app.services.native_file_service import NativeFileService
    from app.services.native_storage_service import NativeStorageError
    try:
        with closing(NativeFileService().iter_children(source, path)) as children:
            next(children, None)
    except NativeStorageError as error:
        raise ValueError("Native could not list this folder. Check the path and service account permissions.") from error


def reconcile(connection, resolve, *, apply, sync, check_readable=readable_folder):
    """Return a report and eligible UUIDs from current Native folder descriptors.

    Unavailable paths stay configured. Their previous identity continues to
    guard access. A paused watch participates in separation and never queues.
    """
    eligible = []
    issues = []
    with connection.cursor() as cursor:
        source, relative, _, _ = exports.lock_configuration(cursor)
        cursor.execute("SELECT f.id, f.source_id, COALESCE(f.relative_path,f.folder_path), "
                       "f.is_active AND s.is_active,s.source_location FROM crawl.folders f "
                       "JOIN crawl.storage_sources s ON s.id=f.source_id ORDER BY f.id")
        watches = cursor.fetchall()
        destination = None
        backup_folder = None
        if source:
            try:
                backup_folder = resolve(source, relative)
                destination = exports.verify_destination(cursor, resolve, source, relative)
                if apply:
                    cursor.execute("UPDATE crawl.windows_export_configuration SET directory_key=%s,windows_path=%s "
                                   "WHERE singleton", (destination["directoryKey"], destination["windowsPath"]))
            except ValueError as error:
                cursor.execute("SELECT windows_path FROM crawl.windows_export_configuration WHERE singleton")
                display_path = cursor.fetchone()[0] or relative
                issues.append(f"Backup destination {display_path}: {error}")
        for folder, watch_source, path, active, root in watches:
            try:
                item = resolve(watch_source, path)
                check_readable(watch_source, path)
                if backup_folder and exports.compare_folders(backup_folder, item):
                    raise ValueError("Overlaps the backup destination.")
                if apply:
                    cursor.execute("UPDATE crawl.folders SET filesystem_device_id=%s,filesystem_directory_id=%s,"
                                   "identity_recorded_at=now() WHERE id=%s", (item["generation"], item["identity"], folder))
                if active:
                    eligible.append(str(folder))
            except ValueError as error:
                if apply and active:
                    cursor.execute("UPDATE crawl.folders SET is_active=false WHERE id=%s", (folder,))
                display_path = PureWindowsPath(root or "") / path
                issues.append(f"Indexing folder {display_path}: {error}")
    report = [f"{len(eligible)} active indexing locations are reachable.", *issues]
    return dict(eligible=len(eligible), folders=eligible if apply and sync else [], report="\n".join(report))


def main():
    """Read a recovery decision from stdin and return non-secret path results to Setup."""
    request = json.load(sys.stdin)
    if request["action"] not in ("review", "finish"):
        raise ValueError("Unknown recovery action.")
    with psycopg.connect(os.environ["DATABASE_URL"]) as connection:
        print(json.dumps(reconcile(connection, exports.resolve_folder, apply=request["action"] == "finish",
                                   sync=request["sync"])))


if __name__ == "__main__":
    main()
