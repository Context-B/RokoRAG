"""Inspect a Windows export in an isolated recovery container.

Setup invokes main with an age identity on stdin, a read-only package mount,
and an empty private WSL volume. prepare verifies both encryption layers and
materializes the physical database for pg_verifybackup in that volume.
"""
from datetime import datetime
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tarfile
from uuid import UUID

from scripts.deployment import backup_package, tde_seal


def prepare(package, identity, staging, postgres_image, installation=None, *, console_image=None, include_material=False):
    """Return review metadata after extracting a compatible database into empty staging.

    installation is the expected UUID for an existing deployment, or None during
    replacement-PC recovery. The caller owns staging and discards the whole
    volume on failure. Nothing from the archive chooses a host path.
    """
    if any(staging.iterdir()):
        raise ValueError("Recovery requires an empty private staging volume.")
    # Allow simultaneous space for the outer plaintext, verified tar and PGDATA.
    budget = shutil.disk_usage(staging).free // 3
    if package.stat().st_size > budget:
        raise ValueError("Insufficient free space for database recovery.")
    with backup_package.verified(package, identity, directory=staging, max_bytes=budget) as (files, manifest):
        metadata = manifest["metadata"]
        if not tde_seal.validate_manifest(manifest):
            raise ValueError("This backup needs a separately retained database keyring.")
        source = UUID(metadata["installation_id"])
        if installation and source != UUID(installation):
            raise ValueError("This backup belongs to a different installation.")
        if metadata["image"] != postgres_image:
            raise ValueError("Choose the release containing the PostgreSQL image recorded in this backup.")
        if metadata.get("console_image") and metadata["console_image"] != console_image:
            raise ValueError("Use the application release that produced this backup.")
        recovery = metadata.get("windows_recovery")
        material = None
        if recovery is not None:
            import pyrage
            try:
                if recovery["version"] != 1:
                    raise ValueError
                material = json.loads(pyrage.decrypt(base64.b64decode(recovery["sealed"], validate=True),
                                                     [pyrage.x25519.Identity.from_str(identity)]))
                if not material["maintenance"]["active"]["client_secret"] or not material["secrets"]["POSTGRES_PASSWORD"]:
                    raise ValueError
            except (KeyError, TypeError, ValueError, pyrage.DecryptError):
                raise ValueError("Backup application sign-in material is incomplete or damaged.") from None
        created = datetime.fromisoformat(metadata["created_at"])
        if created.utcoffset() is None:
            raise ValueError("Backup creation time is missing its time zone.")
        major = metadata["postgres_version"].split(".")[0]
        database = files / "database.tar"
        backup_package.validate_archive(database, major, budget)
        target = staging / "database"
        target.mkdir(mode=0o700)
        with tarfile.open(database, "r:") as archive:
            archive.extractall(target, filter="data")
        manifest_digest = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
        review = dict(release_sha256=metadata.get("release_sha256"), manifest_sha256=manifest_digest, installation_id=str(source), created_at=created.isoformat(), postgres_version=major,
                    database_bytes=database.stat().st_size, database_sha256=manifest["files"]["database.tar"]["sha256"],
                    key_sha256=metadata["tde_recovery"]["sha256"], replacement_ready=material is not None)
        if include_material:
            key = tde_seal.decrypt(files, manifest, identity)
            return dict(review=review, material=material, key=base64.b64encode(key).decode())
        return review


def main():
    """Read private stdin and return the review or recovery material through the calling process pipe."""
    request = json.load(sys.stdin)
    os.umask(0o077)
    review = prepare(Path("/input/package"), request["identity"], Path("/recovery"),
                     request["image"], request.get("installation"), console_image=request["console"],
                     include_material=request.get("material", False))
    print(json.dumps(review))


if __name__ == "__main__":
    main()
