"""Exercise the Windows recovery worker with a real encrypted package.

The tests call prepare in disposable filesystem directories. They use real age
identities and physical archive fixtures and never contact Native or PostgreSQL.
"""
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from console.windows_restore_worker import prepare
from scripts.deployment import backup_package
from tests.test_restore_backup import archive


@pytest.mark.parametrize("problem", [None, "identity", "installation", "image", "damaged", "space"])
def test_review_before_database_replacement(tmp_path, problem, monkeypatch):
    """GIVEN an encrypted Windows export and an empty recovery volume
    WHEN Setup checks the supplied identity, image, installation and capacity
    THEN only a fully verified package produces a physical database candidate.
    """
    stage = tmp_path / "stage"
    stage.mkdir()
    database = tmp_path / "base.tar"
    archive(database)
    source = str(uuid4())
    image = "percona@sha256:" + "a" * 64
    metadata = dict(backup_type="full", image=image, installation_id=source, postgres_version="18.6",
                    created_at=datetime.now(timezone.utc).isoformat())
    recipient, identity = backup_package.generate_key()
    package = tmp_path / "package.tar.age"
    backup_package.publish_package(package, database, metadata, recipient, tde_key=b"private test key")
    if problem == "identity":
        identity = backup_package.generate_key()[1]
    elif problem == "installation":
        source = str(uuid4())
    elif problem == "image":
        image = "incompatible"
    elif problem == "damaged":
        with package.open("rb+") as stream:
            stream.truncate(package.stat().st_size - 1)
    elif problem == "space":
        from types import SimpleNamespace
        monkeypatch.setattr("console.windows_restore_worker.shutil.disk_usage", lambda _: SimpleNamespace(free=1))
    if problem:
        with pytest.raises(ValueError):
            prepare(package, identity, stage, image, source)
        assert list(stage.iterdir()) == []
    else:
        review = prepare(package, identity, stage, image, source)
        assert review["installation_id"] == source
        assert review["postgres_version"] == "18"
        assert (stage / "database/global/pg_control").read_bytes() == b"control"
        assert str(identity) not in str(review)


def test_replacement_credentials_stay_inside_encrypted_recovery(tmp_path):
    """GIVEN a physical copy and the original application's service credentials
    WHEN Windows exports it and a replacement PC verifies and opens the package
    THEN private credentials survive without appearing in the review or in plaintext staging.
    """
    import base64
    import hashlib
    import tarfile
    from console.windows_export_worker import pack
    job = uuid4()
    work = tmp_path / job.hex
    data = work / "database"
    data.mkdir(parents=True)
    physical = tmp_path / "fixture.tar"
    archive(physical)
    with tarfile.open(physical) as contents:
        contents.extractall(data, filter="data")
    recipient, identity = backup_package.generate_key()
    credential = "fixture-password-for-replacement"
    material = dict(secrets=dict(POSTGRES_PASSWORD=credential),
                    maintenance=dict(active=dict(client_secret="fixture-maintenance")),
                    postgres_user="rokorag", postgres_db="rokorag")
    key = b"fixture TDE key"
    source = str(uuid4())
    pack(dict(id=str(job), key=base64.b64encode(key).decode(), key_sha256=hashlib.sha256(key).hexdigest(),
              policy=dict(recipient=recipient, reserve_gib=0, reserve_percent=0), material=material,
              metadata=dict(backup_type="full", image="pg", console_image="console", installation_id=source,
                            postgres_version="18.6", created_at=datetime.now(timezone.utc).isoformat())), staging=tmp_path)
    package = work / "package.tar.age"
    stage = tmp_path / "candidate"
    stage.mkdir()
    with backup_package.verified(package, identity, directory=stage) as (_, manifest):
        assert credential not in str(manifest)
    with pytest.raises(ValueError, match="application release"):
        prepare(package, identity, stage, "pg", console_image="wrong")
    opened = prepare(package, identity, stage, "pg", console_image="console", include_material=True)
    assert opened["material"] == material and base64.b64decode(opened["key"]) == key
    assert opened["review"]["replacement_ready"] and credential not in str(opened["review"])
    assert not any(credential.encode() in file.read_bytes() for file in stage.rglob("*") if file.is_file())


def test_sync_retry_publishes_one_job_per_restored_folder(monkeypatch):
    """GIVEN a repeated restore choice and duplicate eligible folder IDs
    WHEN the indexer submits them against the same saved jobs
    THEN the broker receives one job per folder across both submissions.
    """
    from types import SimpleNamespace
    from app.services import index_start_service as service
    from app.services.windows_restore_sync import submit

    jobs, published = {}, []

    class Jobs:
        """Keep the durable job identity across both invocations of the real submission service."""
        def get(self, job_id):
            """Look up the queued job by its stable UUID, raising on first submission."""
            return jobs[job_id]

        def create(self, scope, *, job_id, **options):
            """Persist the admitted scope under its restore-generated job UUID."""
            jobs[job_id] = SimpleNamespace(job_id=job_id, roots=scope.roots)
            return jobs[job_id]

    monkeypatch.setattr(service, "BulkIndexJobService", Jobs)
    monkeypatch.setattr(service, "CrawlScopeService", lambda: SimpleNamespace(
        get_scope=lambda folder_id: SimpleNamespace(roots=[str(folder_id)])))
    monkeypatch.setattr(service, "EmbeddingProfileService", lambda: SimpleNamespace(get_active_profile=lambda: "active"))
    monkeypatch.setattr(service, "TaskService", lambda: SimpleNamespace(start_bulk_index=published.append))
    monkeypatch.setattr("shared.audit_operations.record_sync", lambda *args: None)
    restore, a, b = uuid4(), str(uuid4()), str(uuid4())
    first = submit(restore, [a, a, b])
    assert first == submit(restore, [a, b])
    assert first["issues"] == []
    assert [str(job.job_id) for job in published] == first["queued"]
    assert [job.roots for job in published] == [[a], [b]]
