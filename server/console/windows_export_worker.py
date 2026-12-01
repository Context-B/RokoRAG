"""Bridge the Windows deployment host to job history and private WSL package staging.

main reads a single JSON command on stdin. Control commands access the Console's
job store. The isolated pack command reads a verified physical backup and writes
only to its job's private staging directory. Key bytes travel on stdin.
"""
import base64
import hashlib
import json
import shutil
from pathlib import Path
import sys
import tarfile
from uuid import UUID
from datetime import datetime, timedelta, timezone

from scripts.deployment import backup_package, export_storage
from scripts.deployment.backup_store import Store, timestamp


def pack(value, staging=Path("/run/rokorag-backup-export")):
    """Seal a verified physical copy and its runtime-matched key into the existing export format."""
    work = staging / UUID(value["id"]).hex
    database = work / "database"
    plain = work / "database.tar"
    key = base64.b64decode(value["key"], validate=True)
    if hashlib.sha256(key).hexdigest() != value["key_sha256"]:
        raise ValueError("Native and PostgreSQL TDE recovery material differ.")
    package = work / "package.tar.age"
    def capacity():
        """Maintain the configured staging reserve while assembling and encrypting the package."""
        export_storage.require_space(work, value["policy"])
    with tarfile.open(plain, "w") as archive:
        for path in sorted(database.rglob("*")):
            capacity()
            if path.is_symlink() or not (path.is_file() or path.is_dir()):
                raise ValueError("Unexpected filesystem entry in the physical backup.")
            archive.add(path, arcname=path.relative_to(database).as_posix(), recursive=False)
    if "material" in value:
        import pyrage
        # The outer tar briefly exists in private staging. Seal credentials
        # before putting them in its manifest, just as for the TDE keyring.
        recipient = pyrage.x25519.Recipient.from_str(value["policy"]["recipient"])
        sealed = pyrage.encrypt(json.dumps(value["material"]).encode(), [recipient])
        value["metadata"]["windows_recovery"] = dict(version=1, sealed=base64.b64encode(sealed).decode())
    backup_package.publish_package(package, plain, value["metadata"], value["policy"]["recipient"],
                                   tde_key=key, check=capacity)
    # Delivery may be offline for days. Retain just the encrypted retry package.
    plain.unlink()
    shutil.rmtree(database)
    return dict(size=package.stat().st_size, sha256=backup_package.checksum(package),
                tde_recovery_included=True, completed_at=timestamp())


def control(value):
    """Read or advance one identified job. Repeated terminal updates cannot affect its successor."""
    from console.services.windows_export_service import dispatch
    store = Store("/var/lib/rokorag/backup-jobs")
    action = value["action"]
    if action == "tick":
        job = dispatch("tick")
        if job:
            job.update(pending=store.get("pending_delivery"), cancel=store.get("cancel_job") == job["id"])
            retry_after = store.get("retry_after")
            if job["pending"] and not job["cancel"] and retry_after and datetime.now(timezone.utc) < datetime.fromisoformat(retry_after):
                return None
        return job
    job = store.active()
    if not job or value["id"] != job["id"]:
        raise ValueError("Backup job is no longer active.")
    if action == "progress":
        store.progress(job["id"], value["stage"], value["message"])
    elif action == "pending":
        store.progress(job["id"], "delivery", "Delivering the verified encrypted package.",
                       documents={"pending_delivery": value["package"], "retry_after": None})
    elif action == "retry-later":
        # Match the host manager's five-minute retry interval while an export volume is offline.
        retry_after = datetime.now(timezone.utc) + timedelta(minutes=5)
        store.progress(job["id"], "delivery", value["message"], documents={"retry_after": retry_after.isoformat()})
    elif action == "cancelled":
        store.progress(job["id"], "cancelled", "Backup cancelled.", "failed", documents={"pending_delivery": None})
    elif action == "failed":
        store.progress(job["id"], "failed", value["message"], "failed")
    elif action == "complete":
        store.progress(job["id"], "complete", "Encrypted export verified and published.", "completed",
                       documents={"last_success": dict(value["package"], exported_at=timestamp()), "pending_delivery": None})
    elif action == "check":
        return store.get("cancel_job") == job["id"]
    else:
        raise ValueError("Unknown export worker action.")
    return None


def main():
    """Read the host's JSON request and return non-secret progress or package metadata on stdout."""
    value = json.load(sys.stdin)
    result = pack(value) if sys.argv[1:] == ["pack"] else control(value)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
