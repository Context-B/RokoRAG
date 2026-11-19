# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.services.file_identity_service import FileChangedDuringHashError, FileIdentityService
from app.services.persistence_service import StoredDocumentIdentity


class FakePersistence:
    def __init__(self, identity: StoredDocumentIdentity | None) -> None:
        self.identity = identity
        self.refreshes: list[tuple[object, ...]] = []
        self.failure = None

    def get_retry_state(self, file_path, folder_id):
        return self.failure

    def get_document_identity(self, _file_path: str) -> StoredDocumentIdentity | None:
        return self.identity

    def refresh_document_identity(self, *args: object) -> None:
        self.refreshes.append(args)


def stored_identity(path: Path, digest: str) -> StoredDocumentIdentity:
    stat = path.stat()
    return StoredDocumentIdentity(
        status="indexed",
        file_hash=digest,
        file_size=stat.st_size,
        mime_type="text/plain",
        indexed_source_modified_ns=stat.st_mtime_ns,
    )


class FileIdentityServiceTests(unittest.TestCase):
    def test_retry_policies_and_overrides(self):
        """
        GIVEN the file identity service fixtures used by this case.
        WHEN service.evaluate() runs.
        THEN service.evaluate(dict(event))['status'] equals 'deferred' and
          service.evaluate(dict(event))['status'] equals 'process'.
        """
        from datetime import datetime,timedelta,timezone
        from uuid import uuid4
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'document.txt'
            path.write_text('same content')
            persistence=FakePersistence(stored_identity(path,'old-success'))
            previous=uuid4()
            persistence.failure=dict(message_id=previous,modified_ns=path.stat().st_mtime_ns,
                size=path.stat().st_size,policy='manual',retry_after=datetime.now(timezone.utc)+timedelta(hours=24))
            service=FileIdentityService(persistence)
            event=dict(file_path=str(path),message_id=str(uuid4()))
            with patch.object(service,'calculate',side_effect=AssertionError('Deferred files must not be hashed')):
                self.assertEqual(service.evaluate(dict(event))['status'],'deferred')
                persistence.failure['policy']='cooldown'
                self.assertEqual(service.evaluate(dict(event))['status'],'deferred')
            persistence.failure['retry_after']=datetime.now(timezone.utc)-timedelta(seconds=1)
            self.assertEqual(service.evaluate(dict(event))['status'],'process')
            persistence.failure['policy']='manual'
            for override in ({'retry_incomplete':True},{'force_reindex':True},{'message_id':str(previous)}):
                self.assertEqual(service.evaluate({**event,**override})['status'],'process')
            persistence.failure['policy']='every'
            self.assertEqual(service.evaluate(dict(event))['status'],'process')
            persistence.failure['policy']='manual'
            path.write_text('changed since failure')
            self.assertEqual(service.evaluate(dict(event))['status'],'process')
            persistence.failure['modified_ns']=None
            self.assertEqual(service.evaluate(dict(event))['status'],'process')

    def test_retry_override_does_not_force_successful_unchanged_files(self):
        """
        GIVEN the file identity service fixtures used by this case.
        WHEN service.evaluate() runs.
        THEN retry override does not force successful unchanged files.
        """
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'file.txt'
            path.write_text('content')
            service=FileIdentityService(FakePersistence(stored_identity(path,'hash')))
            self.assertEqual(service.evaluate({'file_path':str(path),'retry_incomplete':True})['status'],'unchanged')

    def test_unchanged_metadata_skips_without_hashing(self) -> None:
        """
        GIVEN the file identity service fixtures used by this case.
        WHEN service.evaluate() runs.
        THEN unchanged metadata skips without hashing.
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "document.txt"
            path.write_text("same content", encoding="utf-8")
            persistence = FakePersistence(stored_identity(path, "stored-hash"))
            service = FileIdentityService(persistence)  # type: ignore[arg-type]

            with patch.object(service, "_sha256", side_effect=AssertionError("must not hash")):
                result = service.evaluate({"file_path": str(path), "force_reindex": False})

            self.assertEqual(result["status"], "unchanged")
            self.assertEqual(result["reason"], "metadata_unchanged")
            self.assertEqual(len(persistence.refreshes), 1)

    def test_touched_file_with_matching_hash_refreshes_metadata_without_processing(self) -> None:
        """
        GIVEN file identity service with matching hash refreshes metadata without
          processing.
        WHEN str() runs.
        THEN touched file with matching hash refreshes metadata without processing.
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "document.txt"
            path.write_text("same content", encoding="utf-8")
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            identity = stored_identity(path, digest)
            os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 1_000_000_000))
            persistence = FakePersistence(identity)

            result = FileIdentityService(persistence).evaluate(  # type: ignore[arg-type]
                {"file_path": str(path), "force_reindex": False}
            )

            self.assertEqual(result["status"], "unchanged")
            self.assertEqual(result["reason"], "content_unchanged")
            self.assertEqual(result["event"]["file_hash"], digest)
            self.assertEqual(len(persistence.refreshes), 1)

    def test_same_size_content_change_is_processed(self) -> None:
        """
        GIVEN the file identity service fixtures used by this case.
        WHEN str() runs.
        THEN same size content change is processed.
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "document.txt"
            path.write_text("first", encoding="utf-8")
            old_digest = hashlib.sha256(path.read_bytes()).hexdigest()
            identity = stored_identity(path, old_digest)
            path.write_text("other", encoding="utf-8")
            os.utime(path, ns=(path.stat().st_atime_ns, identity.indexed_source_modified_ns + 1_000_000_000))
            persistence = FakePersistence(identity)

            result = FileIdentityService(persistence).evaluate(  # type: ignore[arg-type]
                {"file_path": str(path), "force_reindex": False}
            )

            self.assertEqual(result["status"], "process")
            self.assertNotEqual(result["event"]["file_hash"], old_digest)
            self.assertEqual(persistence.refreshes, [])

    def test_forced_reindex_hashes_and_processes_unchanged_file(self) -> None:
        """
        GIVEN the file identity service fixtures used by this case.
        WHEN str() runs.
        THEN result['status'] equals 'process' and result['event']['file_hash'] equals
          digest.
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "document.txt"
            path.write_text("same content", encoding="utf-8")
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            persistence = FakePersistence(stored_identity(path, digest))

            result = FileIdentityService(persistence).evaluate(  # type: ignore[arg-type]
                {"file_path": str(path), "force_reindex": True}
            )

            self.assertEqual(result["status"], "process")
            self.assertEqual(result["event"]["file_hash"], digest)
            self.assertEqual(result["event"]["mime_type"], "text/plain")
            self.assertEqual(persistence.refreshes, [])

    def test_office_mime_type_is_platform_independent(self) -> None:
        """
        GIVEN the file identity service fixtures used by this case.
        WHEN str() runs.
        THEN office mime type is platform independent.
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "document.docx"
            path.write_bytes(b"test package")

            result = FileIdentityService(FakePersistence(None)).evaluate(  # type: ignore[arg-type]
                {"file_path": str(path), "force_reindex": True}
            )

            self.assertEqual(
                result["event"]["mime_type"],
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )

    def test_hashing_reports_byte_progress(self) -> None:
        """
        GIVEN the file identity service fixtures used by this case.
        WHEN str() runs.
        THEN hashing reports byte progress.
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "document.txt"
            path.write_bytes(b"progress")
            heartbeats: list[int] = []

            FileIdentityService(  # type: ignore[arg-type]
                FakePersistence(None), heartbeat=heartbeats.append
            ).evaluate({"file_path": str(path), "force_reindex": True})

            self.assertEqual(heartbeats, [len(b"progress")])

    def test_file_changed_during_hash_is_rejected_without_refresh(self) -> None:
        """
        GIVEN the file identity service fixtures used by this case.
        WHEN service.evaluate() runs.
        THEN file changed during hash is rejected without refresh.
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "document.txt"
            path.write_text("before", encoding="utf-8")
            persistence = FakePersistence(None)
            service = FileIdentityService(persistence)  # type: ignore[arg-type]

            def mutate_during_hash(_path: Path) -> str:
                path.write_text("changed during hash", encoding="utf-8")
                return "invalid"

            with patch.object(service, "_sha256", side_effect=mutate_during_hash):
                with self.assertRaises(FileChangedDuringHashError):
                    service.evaluate({"file_path": str(path), "force_reindex": False})

            self.assertEqual(persistence.refreshes, [])

    def test_failed_hash_does_not_refresh_identity(self) -> None:
        """
        GIVEN the file identity service fixtures used by this case.
        WHEN service.evaluate() runs.
        THEN failed hash does not refresh identity.
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "document.txt"
            path.write_text("content", encoding="utf-8")
            persistence = FakePersistence(None)
            service = FileIdentityService(persistence)  # type: ignore[arg-type]

            with patch.object(service, "_sha256", side_effect=OSError("read failed")):
                with self.assertRaises(OSError):
                    service.evaluate({"file_path": str(path), "force_reindex": False})

            self.assertEqual(persistence.refreshes, [])


if __name__ == "__main__":
    unittest.main()
