"""Coordinate Windows backup configuration and indexing reservations in the crawl database.

save_destination and check_watch use a caller-owned PostgreSQL transaction and
resolve source-relative directories through the paired Native service. Failed
validation raises ValueError before configuration can be committed.
"""
from pathlib import PureWindowsPath
import os
import psycopg

from psycopg.types.json import Jsonb


def windows_runtime():
    """Return whether the Windows deployment selected Console-managed Native exports."""
    return os.environ.get("ROKORAG_WINDOWS_EXPORTS") == "1"


def resolve_folder(source_id, relative_path, *, probe=False):
    """Resolve one folder through the paired gateway and report actionable Native failures."""
    from app.services.native_file_service import NativeFileService
    from app.services.native_storage_service import NativeStorageError
    from app.dataservices.storage_source_service import StorageSourcePersistenceError
    try:
        return NativeFileService().request(source_id, "probe-export" if probe else "resolve-export", relative_path)
    except (NativeStorageError, StorageSourcePersistenceError) as error:
        reason = "read, write, rename and delete access" if probe else "its path and identity"
        raise ValueError(f"Native could not verify {reason} for {relative_path} on source {source_id}. "
                         "Check the source connection and Windows permissions.") from error


def lock_configuration(cursor):
    """Lock the installation singleton until commit and return the saved destination and policy."""
    cursor.execute("SELECT source_id, relative_path, directory_key, policy "
                   "FROM crawl.windows_export_configuration WHERE singleton FOR UPDATE")
    row = cursor.fetchone()
    if row is None:
        raise ValueError("Backup configuration is unavailable. Check the database migration.")
    return row


def compare_folders(left, right):
    """Return whether verified Native directory descriptors overlap, including either ancestor.

    Volume GUID paths identify local volumes across drive aliases. Distinct UNC
    shares may expose the same subtree, so an unrelated namespace is inconclusive.
    """
    paths = []
    for item in (left, right):
        canonical = item.get("comparisonPath")
        if not isinstance(canonical, str):
            raise ValueError("Native could not resolve the Windows folder. Check the paired Agent version and permissions.")
        path = PureWindowsPath(canonical)
        if not path.is_absolute() or not item.get("directoryKey") or not item.get("windowsPath"):
            raise ValueError("Native could not verify the Windows folder identity.")
        paths.append(path)
    a, b = paths
    if left["directoryKey"] == right["directoryKey"]:
        return True
    if a.anchor.lower() != b.anchor.lower() and not all(
            path.drive.lower().startswith(r"\\?\volume{") for path in paths):
        raise ValueError("Native cannot verify separation across these Windows share aliases.")
    return a == b or a in b.parents or b in a.parents


def check_watch(cursor, resolve, source_id, relative_path):
    """Validate an index reservation under the configuration lock, including paused watches."""
    saved_source, saved_path, key, _ = lock_configuration(cursor)
    if saved_source is None:
        return
    backup = resolve(saved_source, saved_path)
    if backup.get("directoryKey") != key:
        raise ValueError("Native could not verify the saved backup destination. Check its folder identity.")
    if compare_folders(backup, resolve(source_id, relative_path)):
        raise ValueError(f"Choose another indexing folder. {backup['windowsPath']} is the backup destination.")


def verify_destination(cursor, resolve, source_id, relative_path):
    """Return a writable Native directory after comparing every watch inside the caller's lock."""
    if not source_id or not relative_path:
        raise ValueError("Select a Native source and a backup folder.")
    destination = resolve(source_id, relative_path)
    compare_folders(destination, destination)
    cursor.execute("SELECT source_id, COALESCE(relative_path, folder_path) FROM crawl.folders")
    for watch_source, watch_path in cursor.fetchall():
        watch = resolve(watch_source, watch_path)
        if compare_folders(destination, watch):
            raise ValueError(f"Choose another backup folder. {watch['windowsPath']} is watched for indexing.")
    probed = resolve(source_id, relative_path, probe=True)
    if any(probed.get(field) != destination[field] for field in ("directoryKey", "comparisonPath")):
        raise ValueError("The Windows destination changed during verification. Choose it again.")
    return probed


def save_destination(cursor, resolve, source_id, relative_path, policy):
    """Probe the selected destination, check every configured watch, and save policy atomically."""
    _, _, _, previous = lock_configuration(cursor)
    if previous.get("recipient") and previous["recipient"] != policy["recipient"]:
        raise ValueError("Changing the saved encryption recipient requires recovery-key lifecycle support.")
    destination = verify_destination(cursor, resolve, source_id, relative_path)
    cursor.execute("UPDATE crawl.windows_export_configuration SET source_id=%s, relative_path=%s, "
                   "windows_path=%s, directory_key=%s, policy=%s WHERE singleton",
                   (source_id, destination["relativePath"], destination["windowsPath"],
                    destination["directoryKey"], Jsonb(policy)))


def dispatch(action, payload=None, *, audit_context=None):
    """Apply Console actions or return status. Job admission and policy writes share the watch lock."""
    from datetime import datetime, timezone
    from scripts.deployment.backup_store import Store
    from scripts.deployment.export_storage import validate_policy, due
    from shared.audit_context import AuditContext
    from shared.audit_operations import record_sync
    store = Store("/var/lib/rokorag/backup-jobs")
    payload = payload or {}
    with psycopg.connect(os.environ["DATABASE_URL"]) as db, db.cursor() as cursor:
        source, relative, key, policy = lock_configuration(cursor)
        cursor.execute("SELECT windows_path FROM crawl.windows_export_configuration WHERE singleton")
        path, = cursor.fetchone()
        active = store.active()
        if action == "status":
            with store.connect() as jobs:
                history = [dict(row) for row in jobs.execute(
                    "SELECT id, state, stage, message, created_at, updated_at FROM jobs ORDER BY created_at DESC LIMIT 20")]
            reason = ("Finish or cancel the current backup." if active else
                      "Save a Windows destination and public age key." if not source or not policy.get("recipient") else "")
            pending = store.get("pending_delivery")
            return dict(windows=True, state="configured" if source else "unconfigured", policy=policy,
                        source_id=str(source or ""), relative_path=relative, export_path=path, storage_ready=bool(source),
                        can_backup=not reason, backup_blocked_reason=reason, can_cancel=bool(active and not pending),
                        cancellation_requested=bool(active and store.get("cancel_job") == active["id"]),
                        latest=store.get("last_success"), job=store.latest(), history=history, pending_delivery=pending)
        if action == "tick":
            now = datetime.now(timezone.utc)
            if not active and policy.get("enabled") and due(policy, store.get("last_attempt"), now):
                action = "backup"
                audit_context = AuditContext.system()
            else:
                return active
        if audit_context is None:
            raise ValueError("Backup actions require an administrator.")
        event = {"backup": "backup.start", "cancel-backup": "backup.cancel",
                 "cancel-delivery": "backup.cancel"}.get(action, "backup.configure")
        record_sync(audit_context, event, "attempt", "REQUESTED", action)
        if action == "configure":
            if active:
                raise ValueError("Finish or cancel the current backup and delivery before changing settings.")
            save_destination(cursor, resolve_folder, payload["source_id"], payload["folder_path"], validate_policy(payload))
            if not store.get("last_attempt") or (payload.get("enabled") and not policy.get("enabled")):
                store.put("last_attempt", datetime.now(timezone.utc).isoformat())
        elif action == "backup":
            if active or not source or not policy.get("recipient"):
                raise ValueError("Save backup settings and finish any active job before starting a backup.")
            target = verify_destination(cursor, resolve_folder, source, relative)
            if target["directoryKey"] != key:
                raise ValueError("The selected Windows directory changed. Save the destination again.")
            store.enqueue("backup", dict(source_id=str(source), relative_path=relative, directory_key=key,
                                       windows_path=path, policy=policy), audit_context=audit_context, mark_attempt=True)
        elif action in {"cancel-backup", "cancel-delivery"}:
            if not active or active["id"] != payload.get("job_id"):
                raise ValueError("The active job changed. Refresh backup status.")
            if (action == "cancel-delivery") != bool(store.get("pending_delivery")):
                raise ValueError("The job stage changed. Refresh backup status.")
            store.put("cancel_job", active["id"])
        elif action == "retry-delivery":
            if not active or active["id"] != payload.get("job_id") or not store.get("pending_delivery"):
                raise ValueError("There is no pending package to deliver.")
            store.put("retry_after", None)
        elif action == "disable":
            cursor.execute("UPDATE crawl.windows_export_configuration SET policy=policy || %s WHERE singleton",
                           (Jsonb({"enabled": False}),))
        else:
            raise ValueError("Unknown Windows backup action.")
        db.commit()
        record_sync(audit_context, event, "succeeded", "COMPLETED", action)
        return store.active()
