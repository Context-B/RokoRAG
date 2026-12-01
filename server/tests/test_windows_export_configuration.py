"""Exercise Windows backup reservations through their shared PostgreSQL transaction boundary.

Tests use a disposable database created under ROKORAG_TEST_POSTGRES, and delete
only that database afterwards. Native descriptors model two sources of one volume.
"""
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PureWindowsPath
from threading import Barrier
from uuid import uuid4

import psycopg
from psycopg import sql
import pytest

from console.services.windows_export_service import compare_folders, save_destination, check_watch


def resolve(source, path, *, probe=False):
    """Return a canonical directory descriptor independent of the source used to reach it."""
    canonical = PureWindowsPath("D:/Data") / path
    return dict(windowsPath=str(canonical), comparisonPath=str(canonical), relativePath=path,
                directoryKey=str(canonical).casefold())


@pytest.fixture
def database():
    """Create and drop a unique database so concurrent commits use real independent sessions."""
    admin = os.getenv("ROKORAG_TEST_POSTGRES")
    if not admin:
        pytest.skip("Set ROKORAG_TEST_POSTGRES to a PostgreSQL test instance with CREATEDB.")
    name = "export_test_" + uuid4().hex
    with psycopg.connect(admin, autocommit=True) as db:
        db.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0 ENCODING 'UTF8'").format(sql.Identifier(name)))
    dsn = psycopg.conninfo.make_conninfo(admin, dbname=name)
    try:
        with psycopg.connect(dsn) as db:
            db.execute("CREATE SCHEMA crawl; CREATE TABLE crawl.storage_sources(id uuid PRIMARY KEY); "
                       "CREATE TABLE crawl.folders(source_id uuid, relative_path text, folder_path text, is_active boolean)")
            migration = Path(__file__).resolve().parents[1] / "deployment/sql/migrations/crawl/012_windows_export_configuration.sql"
            db.execute(migration.read_text().split("-- migrate:down")[0])
        yield dsn
    finally:
        with psycopg.connect(admin, autocommit=True) as db:
            db.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


@pytest.fixture
def selections(database):
    """Return two independent Native source UUIDs resolving to the same physical directory tree."""
    ids = uuid4(), uuid4()
    with psycopg.connect(database) as db:
        for source in ids:
            db.execute("INSERT INTO crawl.storage_sources VALUES (%s)", (source,))
    return ids


def save_watch(cursor, source, path, active=False):
    """Persist a configured watch after checking the same lock used by the Console save path."""
    check_watch(cursor, resolve, source, path)
    cursor.execute("INSERT INTO crawl.folders VALUES (%s,%s,%s,%s)", (source, path, path, active))


@pytest.mark.parametrize("path,conflict", [("DOCS/", True), ("Docs/Backups", True), (".", True),
                                          ("Backups", False), ("Docs-old", False)])
@pytest.mark.parametrize("watch_first", [True, False])
def test_bidirectional_paths(database, selections, path, conflict, watch_first):
    """GIVEN two equivalent sources and a paused watch WHEN either is saved first THEN only disjoint paths coexist."""
    backup, watch = selections
    with psycopg.connect(database) as db, db.cursor() as cursor:
        def destination():
            save_destination(cursor, resolve, backup, path, {"recipient": "public"})
        def indexing():
            save_watch(cursor, watch, "Docs")
        first, second = (indexing, destination) if watch_first else (destination, indexing)
        first()
        db.commit()
        if conflict:
            with pytest.raises(ValueError, match="watched for indexing|backup destination"):
                second()
        else:
            second()
        assert db.execute("SELECT count(*) FROM crawl.folders").fetchone()[0] == int(watch_first or not conflict)
        assert bool(db.execute("SELECT source_id FROM crawl.windows_export_configuration").fetchone()[0]) == (not watch_first or not conflict)


def test_competing_first_saves(database, selections):
    """GIVEN an empty installation WHEN administrators concurrently reserve nested paths THEN only one commits."""
    barrier = Barrier(2)
    def save(is_backup):
        try:
            with psycopg.connect(database) as db, db.cursor() as cursor:
                barrier.wait()
                if is_backup:
                    save_destination(cursor, resolve, selections[0], "Docs/B", {"recipient": "public"})
                else:
                    save_watch(cursor, selections[1], "Docs")
            return True
        except ValueError:
            return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(save, [True, False])) == [False, True]


def test_edits_keep_previous_configuration(database, selections):
    """GIVEN saved siblings WHEN either edit overlaps or re-enables a conflicting watch THEN both saved paths survive."""
    with psycopg.connect(database) as db, db.cursor() as cursor:
        save_watch(cursor, selections[1], "Docs")
        save_destination(cursor, resolve, selections[0], "Backups", {"recipient": "public"})
        db.commit()
        with pytest.raises(ValueError, match="watched for indexing"):
            save_destination(cursor, resolve, selections[0], ".", {"recipient": "public"})
        with pytest.raises(ValueError, match="backup destination"):
            check_watch(cursor, resolve, selections[1], "Backups/Docs")
        assert db.execute("SELECT relative_path FROM crawl.windows_export_configuration").fetchone() == ("Backups",)
        assert db.execute("SELECT relative_path,is_active FROM crawl.folders").fetchone() == ("Docs", False)


def test_manual_schedule_and_pending_delivery(database, selections, tmp_path, monkeypatch):
    """GIVEN manual-only settings WHEN an enabled schedule becomes due THEN one pinned job blocks destination edits until delivery finishes."""
    from console import windows_export_worker as worker
    from console.services import windows_export_service as exports
    from scripts.deployment import backup_package, backup_store
    from shared.audit_context import AuditContext

    monkeypatch.setenv("DATABASE_URL", database)
    store = backup_store.Store(tmp_path / "jobs")
    monkeypatch.setattr(backup_store, "Store", lambda _: store)
    monkeypatch.setattr(worker, "Store", lambda _: store)
    monkeypatch.setattr(exports, "resolve_folder", resolve)
    monkeypatch.setattr("shared.audit_operations.record_sync", lambda *args, **kwargs: None)
    policy = dict(source_id=str(selections[0]), folder_path="Backups", recipient=backup_package.generate_key()[0])
    admin = AuditContext.system()
    assert not exports.dispatch("status")["can_backup"]
    exports.dispatch("configure", policy, audit_context=admin)
    assert exports.dispatch("status")["can_backup"]
    assert exports.dispatch("tick") is None
    policy["enabled"] = True
    exports.dispatch("configure", policy, audit_context=admin)
    store.put("last_attempt", "2000-01-01T00:00:00+00:00")
    job = exports.dispatch("tick")
    assert exports.dispatch("tick")["id"] == job["id"]
    pending = {"name": "package.tar.age", "export_path": resolve(None, "Backups")["windowsPath"]}
    worker.control(dict(action="pending", id=job["id"], package=pending))
    with pytest.raises(ValueError, match="Finish or cancel"):
        exports.dispatch("configure", dict(policy, folder_path="Other"), audit_context=admin)
    assert exports.dispatch("status")["pending_delivery"] == pending
    worker.control(dict(action="complete", id=job["id"], package=pending))
    exports.dispatch("configure", dict(policy, folder_path="Other"), audit_context=admin)
    state = exports.dispatch("status")
    assert state["can_backup"] and state["job"]["state"] == "completed"
    assert state["export_path"] != state["latest"]["export_path"]
    assert exports.dispatch("tick") is None


def test_unverifiable_destination_keeps_settings(database, selections):
    """GIVEN a saved destination WHEN a new destination fails its Windows write probe THEN the previous folder and policy survive."""
    def denied(source, path, *, probe=False):
        """Model a browseable folder whose delivering identity lacks write access."""
        if probe:
            raise ValueError("Windows denied write access")
        return resolve(source, path)
    with psycopg.connect(database) as db, db.cursor() as cursor:
        save_destination(cursor, resolve, selections[0], "Safe", {"recipient": "public"})
        db.commit()
        with pytest.raises(ValueError, match="denied"):
            save_destination(cursor, denied, selections[1], "ReadOnly", {"recipient": "public", "enabled": True})
        assert db.execute("SELECT relative_path, policy FROM crawl.windows_export_configuration").fetchone() == ("Safe", {"recipient": "public"})


@pytest.mark.parametrize("sync", [False, True])
def test_restored_folder_reachability_and_choice(database, selections, sync):
    """GIVEN active, paused and unreachable watches on a replacement PC
    WHEN Setup applies the administrator's sync choice after checking Native
    THEN eligible watches adopt current identities and only opted-in syncs are returned.
    """
    from console.windows_restore_locations import reconcile

    def native(source, path, *, probe=False):
        """Return replacement directory identities or a concrete reachability failure."""
        if path == "Missing":
            raise ValueError("Drive offline.")
        return dict(resolve(source, path, probe=probe), generation="new-drive", identity="current-" + path)

    def readable(source, path):
        """Represent a folder that resolves by name but denies enumeration to Native."""
        if path == "Denied":
            raise ValueError("Listing denied.")

    watch_ids = {path: uuid4() for path in ("Docs", "Paused", "Missing", "Denied")}
    with psycopg.connect(database) as db:
        db.execute("ALTER TABLE crawl.storage_sources ADD COLUMN is_active boolean DEFAULT true, ADD COLUMN source_location text")
        db.execute("ALTER TABLE crawl.folders ADD COLUMN id uuid, ADD COLUMN filesystem_device_id text, "
                   "ADD COLUMN filesystem_directory_id text, ADD COLUMN identity_recorded_at timestamptz")
        with db.cursor() as cursor:
            save_destination(cursor, native, selections[0], "Backups", {"recipient": "key", "enabled": True})
        for path, identifier in watch_ids.items():
            db.execute("INSERT INTO crawl.folders(id,source_id,relative_path,is_active,filesystem_device_id) "
                       "VALUES (%s,%s,%s,%s,'previous')", (identifier, selections[1], path, path != "Paused"))
        review = reconcile(db, native, apply=False, sync=False, check_readable=readable)
        assert review["eligible"] == 1 and "Drive offline" in review["report"]
        assert db.execute("SELECT DISTINCT filesystem_device_id FROM crawl.folders").fetchall() == [("previous",)]
        result = reconcile(db, native, apply=True, sync=sync, check_readable=readable)
        assert result["folders"] == ([str(watch_ids["Docs"])] if sync else [])
        assert db.execute("SELECT relative_path,is_active,filesystem_device_id FROM crawl.folders "
                          "ORDER BY relative_path").fetchall() == [
                              ("Denied", False, "previous"), ("Docs", True, "new-drive"),
                              ("Missing", False, "previous"), ("Paused", False, "new-drive")]
        assert db.execute("SELECT policy->>'enabled' FROM crawl.windows_export_configuration").fetchone() == ("true",)
