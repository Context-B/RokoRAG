# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

from fastapi import HTTPException

from app.api.routes import indexing
from app.schemas.indexing import IndexScopeRequest


class IndexingRouteTests(unittest.TestCase):
    def test_resume_backoff_keeps_same_run_without_publishing_scan(self):
        """
        GIVEN the indexing routes case configured with identifier and resumed.
        WHEN indexing.resume_bulk_index_job() runs.
        THEN resume backoff keeps same run without publishing scan.
        """
        identifier = UUID('11111111-1111-1111-1111-111111111111')
        resumed = SimpleNamespace(status='running', run_number=1)
        with (
            patch.object(indexing, '_get_bulk_job', return_value=SimpleNamespace(status='backoff')),
            patch.object(indexing.bulk_jobs, 'resume_provider', return_value=resumed) as resume,
            patch.object(indexing, 'TaskService') as tasks,
        ):
            self.assertIs(indexing.resume_bulk_index_job(identifier), resumed)
        resume.assert_called_once_with(identifier)
        tasks.assert_not_called()

    def test_resume_paused_batch_does_not_publish_a_new_scan(self):
        """
        GIVEN the indexing routes case configured with identifier and resumed.
        WHEN indexing.resume_bulk_index_job() runs.
        THEN resume paused batch does not publish a new scan.
        """
        identifier = UUID('11111111-1111-1111-1111-111111111111')
        resumed = SimpleNamespace(status='running', run_number=1)
        with (
            patch.object(indexing, '_get_bulk_job', return_value=SimpleNamespace(status='paused')),
            patch.object(indexing.bulk_jobs, 'resume_provider', return_value=resumed) as resume,
            patch.object(indexing, 'TaskService') as tasks,
        ):
            self.assertIs(indexing.resume_bulk_index_job(identifier), resumed)
        resume.assert_called_once_with(identifier)
        tasks.assert_not_called()

    def test_retry_override_is_passed_to_shared_sync_start(self):
        """
        GIVEN the indexing routes fixtures used by this case.
        WHEN indexing._start_bulk_index() runs.
        THEN retry override is passed to shared sync start.
        """
        with patch('app.services.index_start_service.start_index') as start:
            request=IndexScopeRequest(folder_id='11111111-1111-1111-1111-111111111111',retry_incomplete=True)
            indexing._start_bulk_index(force_reindex=False,request=request)
        self.assertTrue(start.call_args.kwargs['retry_incomplete'])
        self.assertFalse(start.call_args.kwargs['force_reindex'])

    def test_clear_completed_counters(self):
        """
        GIVEN the indexing routes fixtures used by this case.
        WHEN indexing.clear_completed_counters() runs.
        THEN indexing.clear_completed_counters() equals {'cleared': 2} and clear
          receives the expected call.
        """
        with patch.object(indexing.bulk_jobs, 'clear_completed_counters', return_value={'cleared':2}) as clear:
            self.assertEqual(indexing.clear_completed_counters(), {'cleared':2})
        clear.assert_called_once_with()

    def test_bulk_index_requires_one_folder(self) -> None:
        """
        GIVEN the indexing routes fixtures used by this case.
        WHEN indexing._start_bulk_index() runs.
        THEN bulk index requires one folder.
        """
        for request in (IndexScopeRequest(), IndexScopeRequest(source_id="11111111-1111-1111-1111-111111111111")):
            with self.subTest(request=request), patch.object(indexing.bulk_jobs, "create") as create:
                with self.assertRaises(HTTPException) as raised:
                    indexing._start_bulk_index(force_reindex=False, request=request)
                self.assertEqual(raised.exception.status_code, 422)
                create.assert_not_called()

    def test_duplicate_active_folder_job_is_not_published(self) -> None:
        """
        GIVEN an active indexing job for the selected folder.
        WHEN a new bulk index request encounters the uniqueness constraint.
        THEN the route returns a conflict without publishing another job.
        """
        from tests.console_auth_fixtures import confirmed_native_audit

        with (
            confirmed_native_audit(),
            patch.object(indexing.scope_service, "get_scope", return_value=SimpleNamespace(roots=["/data/files"])),
            patch.object(indexing.embedding_profiles, "get_active_profile"),
            patch.object(indexing.bulk_jobs, "create", side_effect=indexing.UniqueViolation()),
            patch.object(indexing.TaskService, "start_bulk_index") as publish,
            self.assertRaises(HTTPException) as raised,
        ):
            indexing._start_bulk_index(force_reindex=False, request=IndexScopeRequest(folder_id="11111111-1111-1111-1111-111111111111"))
        self.assertEqual(raised.exception.status_code, 409)
        publish.assert_not_called()

    def test_arbitrary_message_submission_routes_are_not_registered(self) -> None:
        """
        GIVEN the indexing routes case configured with paths.
        WHEN the test evaluates the prepared state.
        THEN arbitrary message submission routes are not registered.
        """
        paths = {route.path for route in indexing.router.routes}

        self.assertNotIn("/indexing/process", paths)
        self.assertNotIn("/indexing/scan/full", paths)
        self.assertNotIn("/indexing/scan/incremental", paths)

    def test_bulk_index_is_not_created_without_an_active_watched_folder(self) -> None:
        """
        GIVEN the indexing routes case configured with scope.
        WHEN indexing._start_bulk_index() runs.
        THEN bulk index is not created without an active watched folder.
        """
        scope = SimpleNamespace(roots=[])
        with (
            patch.object(indexing.scope_service, "get_scope", return_value=scope),
            patch.object(indexing.bulk_jobs, "create") as create,
            self.assertRaises(HTTPException) as raised,
        ):
            indexing._start_bulk_index(force_reindex=True, request=IndexScopeRequest(folder_id="11111111-1111-1111-1111-111111111111"))

        self.assertEqual(raised.exception.status_code, 409)
        self.assertIn("watched folder", raised.exception.detail)
        create.assert_not_called()

    def test_bulk_index_is_not_created_without_an_embedding_profile(self) -> None:
        """
        GIVEN the indexing routes case configured with scope.
        WHEN indexing._start_bulk_index() runs.
        THEN bulk index is not created without an embedding profile.
        """
        scope = SimpleNamespace(roots=["/data/rokorag/files"])
        with (
            patch.object(indexing.scope_service, "get_scope", return_value=scope),
            patch.object(
                indexing.embedding_profiles,
                "get_active_profile",
                side_effect=RuntimeError("No active default embedding profile is configured."),
            ),
            patch.object(indexing.bulk_jobs, "create") as create,
            self.assertRaises(HTTPException) as raised,
        ):
            indexing._start_bulk_index(force_reindex=True, request=IndexScopeRequest(folder_id="11111111-1111-1111-1111-111111111111"))

        self.assertEqual(raised.exception.status_code, 409)
        self.assertIn("embedding profile", raised.exception.detail)
        create.assert_not_called()

    def test_bulk_index_passes_folder_scope_to_the_scope_service(self) -> None:
        """
        GIVEN a watched folder with an active embedding profile.
        WHEN the client requests bulk indexing for that folder ID.
        THEN scope resolution uses the selected folder and the route returns the created
          job.
        """
        folder_id = "11111111-1111-1111-1111-111111111111"
        scope = SimpleNamespace(roots=["/data/rokorag/files"])
        job = SimpleNamespace(job_id="job-1")
        from tests.console_auth_fixtures import confirmed_native_audit

        with (
            confirmed_native_audit(),
            patch.object(
                indexing.scope_service, "get_scope", return_value=scope
            ) as get_scope,
            patch.object(indexing.embedding_profiles, "get_active_profile"),
            patch.object(indexing.bulk_jobs, "create", return_value=job),
            patch.object(indexing.bulk_jobs, "get", return_value=job),
            patch.object(indexing.TaskService, "start_bulk_index"),
        ):
            result = indexing._start_bulk_index(
                force_reindex=False,
                request=IndexScopeRequest(folder_id=folder_id),
            )

        self.assertIs(result, job)
        get_scope.assert_called_once_with(
            folder_id=UUID(folder_id)
        )

    def test_bulk_index_rejects_source_and_folder_scope_together(self) -> None:
        """
        GIVEN the indexing routes fixtures used by this case.
        WHEN indexing._start_bulk_index() runs.
        THEN bulk index rejects source and folder scope together.
        """
        with self.assertRaises(HTTPException) as raised:
            indexing._start_bulk_index(
                force_reindex=False,
                request=IndexScopeRequest(
                    source_id="11111111-1111-1111-1111-111111111111",
                    folder_id="22222222-2222-2222-2222-222222222222",
                ),
            )

        self.assertEqual(raised.exception.status_code, 422)


if __name__ == "__main__":
    unittest.main()
