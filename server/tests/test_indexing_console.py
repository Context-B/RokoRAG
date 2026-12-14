# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import json
import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from jinja2 import Environment, FileSystemLoader, select_autoescape
from fastapi.responses import HTMLResponse

from console.main import indexing_overview, cancel_index_job, clear_completed_index_counters
from console.services.indexing_service import (
    IndexingService,
    IndexingServiceError,
    StorageSourceResult,
    _display_failure_error,
    _error_detail,
)
from console.indexing_readiness import indexing_blockers


class _Response:
    def __init__(self, payload: dict[str, object] | None) -> None:
        self.body = json.dumps(payload).encode("utf-8")

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def read(self) -> bytes:
        return self.body


class IndexingServiceTests(unittest.TestCase):
    @staticmethod
    def job_payload(**updates: object) -> dict[str, object]:
        payload: dict[str, object] = {
            "job_id": "11111111-1111-1111-1111-111111111111",
            "workflow_id": "bulk-index-11111111-1111-1111-1111-111111111111-1",
            "run_number": 1,
            "mode": "update",
            "status": "queued",
            "discovered": 0,
            "queued": 0,
            "completed": 0,
            "indexed": 0,
            "unchanged": 0,
            "no_text": 0,
            "skipped": 0,
            "unsupported": 0,
            "deleted": 0,
            "failed": 0,
            "error": None,
        }
        payload.update(updates)
        return payload

    def test_completion_timestamps_reach_the_console(self):
        """
        GIVEN the indexing console fixtures used by this case.
        WHEN IndexingService._job() runs.
        THEN result.traversal_completed_at equals '2026-09-12T08:20:19Z' and
          result.discovery_completed_at equals '2026-09-12T08:20:20Z'.
        """
        result = IndexingService._job(self.job_payload(
            traversal_completed_at='2026-09-12T08:20:19Z', discovery_completed_at='2026-09-12T08:20:20Z'))
        self.assertEqual(result.traversal_completed_at, '2026-09-12T08:20:19Z')
        self.assertEqual(result.discovery_completed_at, '2026-09-12T08:20:20Z')

    def test_update_index_uses_non_forced_endpoint(self) -> None:
        """
        GIVEN the indexing console fixtures used by this case.
        WHEN service.update_index() runs.
        THEN update index uses non forced endpoint.
        """
        service = IndexingService("http://rokorag:8000")
        with patch(
            "console.services.indexing_service.urlopen",
            return_value=_Response(self.job_payload()),
        ) as open_request:
            result = service.update_index()

        request = open_request.call_args.args[0]
        self.assertEqual(request.full_url, "http://rokorag:8000/indexing/update-index")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(result.status, "queued")
        self.assertEqual(result.mode, "update")

    def test_full_reindex_uses_forced_endpoint(self) -> None:
        """
        GIVEN the indexing console fixtures used by this case.
        WHEN service.full_reindex() runs.
        THEN full reindex uses forced endpoint.
        """
        service = IndexingService("http://rokorag:8000")
        payload = self.job_payload(
            mode="force",
            status="running",
            discovered=6,
            queued=6,
            completed=2,
        )
        with patch(
            "console.services.indexing_service.urlopen",
            return_value=_Response(payload),
        ) as open_request:
            result = service.full_reindex()

        request = open_request.call_args.args[0]
        self.assertEqual(request.full_url, "http://rokorag:8000/indexing/reindex/full")
        self.assertEqual(result.mode, "force")
        self.assertEqual(result.queued, 6)
        self.assertEqual(result.completed, 2)

    def test_scoped_index_operations_send_the_selected_target(self) -> None:
        """
        GIVEN the indexing console fixtures used by this case.
        WHEN service.update_index() runs.
        THEN json.loads() equals {'source_id': 'source-1'} and json.loads() equals
          {'folder_id': 'folder-1'}.
        """
        service = IndexingService("http://rokorag:8000")
        with patch(
            "console.services.indexing_service.urlopen",
            side_effect=[
                _Response(self.job_payload()),
                _Response(self.job_payload(mode="force")),
            ],
        ) as open_request:
            service.update_index(source_id="source-1")
            service.full_reindex(folder_id="folder-1")

        requests = [call.args[0] for call in open_request.call_args_list]
        self.assertEqual(json.loads(requests[0].data), {"source_id": "source-1"})
        self.assertEqual(json.loads(requests[1].data), {"folder_id": "folder-1"})

    def test_job_status_cancel_and_resume_use_durable_job_endpoints(self) -> None:
        """
        GIVEN the indexing console fixtures used by this case.
        WHEN service.resume_job() runs.
        THEN requests[0].full_url equals 'http://rokorag:8000/indexing/jobs/job-1' and
          requests[0].get_method() equals 'GET'.
        """
        service = IndexingService("http://rokorag:8000")
        with patch(
            "console.services.indexing_service.urlopen",
            side_effect=[
                _Response(self.job_payload(status="running")),
                _Response(self.job_payload(status="cancel_requested")),
                _Response(self.job_payload(status="running", run_number=2)),
            ],
        ) as open_request:
            service.get_job("job-1")
            service.cancel_job("job-1")
            resumed = service.resume_job("job-1")

        requests = [call.args[0] for call in open_request.call_args_list]
        self.assertEqual(requests[0].full_url, "http://rokorag:8000/indexing/jobs/job-1")
        self.assertEqual(requests[0].get_method(), "GET")
        self.assertEqual(requests[1].get_method(), "POST")
        self.assertTrue(requests[1].full_url.endswith("/jobs/job-1/cancel"))
        self.assertTrue(requests[2].full_url.endswith("/jobs/job-1/resume"))
        self.assertEqual(resumed.run_number, 2)

    def test_latest_job_restores_persisted_status(self) -> None:
        """
        GIVEN the indexing console fixtures used by this case.
        WHEN service.latest_job() runs.
        THEN latest job restores persisted status.
        """
        service = IndexingService("http://rokorag:8000")
        with patch(
            "console.services.indexing_service.urlopen",
            return_value=_Response(
                self.job_payload(status="completed", completed=6, queued=6)
            ),
        ) as open_request:
            result = service.latest_job()

        request = open_request.call_args.args[0]
        self.assertEqual(
            request.full_url,
            "http://rokorag:8000/indexing/jobs/latest",
        )
        self.assertEqual(request.get_method(), "GET")
        self.assertIsNotNone(result)
        self.assertEqual(result.status, "completed")

    def test_latest_job_allows_an_install_without_jobs(self) -> None:
        """
        GIVEN the indexing console fixtures used by this case.
        WHEN service.latest_job() runs.
        THEN latest job allows an install without jobs.
        """
        service = IndexingService("http://rokorag:8000")
        with patch(
            "console.services.indexing_service.urlopen",
            return_value=_Response(None),
        ):
            result = service.latest_job()

        self.assertIsNone(result)

    def test_failure_details_use_paged_job_endpoint(self) -> None:
        """
        GIVEN the indexing console fixtures used by this case.
        WHEN service.get_failures() runs.
        THEN request.full_url equals the expected text and request.get_method() equals
          'GET'.
        """
        service = IndexingService("http://rokorag:8000")
        payload = {
            "job_id": "job-1",
            "total": 1,
            "limit": 50,
            "offset": 0,
            "items": [
                {
                    "item_id": 7,
                    "operation": "upsert",
                    "file_path": "/data/broken.pdf",
                    "disposition": "failed",
                    "error": "Docling request failed",
                }
            ],
        }
        with patch(
            "console.services.indexing_service.urlopen",
            return_value=_Response(payload),
        ) as open_request:
            failures = service.get_failures("job-1")

        request = open_request.call_args.args[0]
        self.assertEqual(
            request.full_url,
            "http://rokorag:8000/indexing/jobs/job-1/failures?limit=50&offset=0",
        )
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(failures.total, 1)
        self.assertEqual(failures.items[0].file_path, "/data/broken.pdf")
        self.assertEqual(failures.items[0].disposition, "failed")

    def test_native_read_failure_is_explained_without_internal_exception_name(self) -> None:
        """
        GIVEN the indexing console fixtures used by this case.
        WHEN _display_failure_error() runs.
        THEN native read failure is explained without internal exception name.
        """
        message = _display_failure_error(
            "NativeStorageError: The source is inactive, changed, or the path cannot "
            "be read. Check access and retry. Junctions and symbolic links are not supported."
        )

        self.assertNotIn("NativeStorageError", message)
        self.assertIn("file still exists at the displayed path", message)
        self.assertIn("run Sync again", message)

    def test_mount_identity_inspection_sends_relative_path(self) -> None:
        """
        GIVEN the indexing console fixtures used by this case.
        WHEN service.inspect_mount() runs.
        THEN request.full_url equals 'http://rokorag:8000/crawl/mount-identity' and
          json.loads() equals {'source_id': 'source-1', 'relative_path': 'Finance'}.
        """
        service = IndexingService("http://rokorag:8000")
        payload = {
            "relative_path": "Finance",
            "runtime_path": "/data/rokorag/Finance",
            "device_id": "10",
            "directory_id": "20",
        }
        with patch(
            "console.services.indexing_service.urlopen",
            return_value=_Response(payload),
        ) as open_request:
            identity = service.inspect_mount("source-1", "Finance")

        request = open_request.call_args.args[0]
        self.assertEqual(
            request.full_url,
            "http://rokorag:8000/crawl/mount-identity",
        )
        self.assertEqual(
            json.loads(request.data),
            {"source_id": "source-1", "relative_path": "Finance"},
        )
        self.assertEqual(identity.directory_id, "20")

    def test_available_folders_are_loaded_from_the_mount_api(self) -> None:
        """
        GIVEN the indexing console fixtures used by this case.
        WHEN available_folders() runs.
        THEN available folders are loaded from the mount API.
        """
        with patch(
            "console.services.indexing_service.urlopen",
            return_value=_Response(
                [{"relative_path": "Finance"}, {"relative_path": "Legal"}]
            ),
        ) as open_request:
            folders = IndexingService("http://rokorag:8000").available_folders("source-1")

        request = open_request.call_args.args[0]
        self.assertEqual(
            request.full_url,
            "http://rokorag:8000/crawl/storage-sources/source-1/available-folders",
        )
        self.assertEqual([folder.relative_path for folder in folders], ["Finance", "Legal"])

    def test_storage_sources_are_loaded_with_health(self) -> None:
        """
        GIVEN indexing console with health.
        WHEN storage_sources() runs.
        THEN storage sources are loaded with health.
        """
        with patch(
            "console.services.indexing_service.urlopen",
            return_value=_Response(
                [
                    {
                        "source_id": "source-1",
                        "display_name": "Finance share",
                        "source_type": "smb",
                        "source_location": "//fileserver/finance",
                        "watched_folder_count": 3,
                        "health_status": "healthy",
                        "health_message": None,
                    }
                ]
            ),
        ):
            sources = IndexingService("http://rokorag:8000").storage_sources()

        self.assertEqual(sources[0].type_label, "Windows/SMB share")
        self.assertEqual(sources[0].watched_folder_count, 3)
        self.assertEqual(sources[0].health_status, "healthy")

    def test_storage_source_creation_posts_non_secret_configuration(self) -> None:
        """
        GIVEN the indexing console fixtures used by this case.
        WHEN create_storage_source() runs.
        THEN sent.full_url equals the expected text and payload['secret_reference']
          equals '/run/secrets/finance'.
        """
        from console.services.indexing_service import StorageSourceInput

        response = _Response(
            {
                "source_id": "source-1",
                "display_name": "Finance",
                "source_type": "smb",
                "source_location": "//server/share",
                "watched_folder_count": 0,
                "health_status": "unknown",
                "health_message": "Waiting for verification.",
            }
        )
        with patch(
            "console.services.indexing_service.urlopen", return_value=response
        ) as request:
            source = IndexingService("http://rokorag:8000").create_storage_source(
                StorageSourceInput(
                    display_name="Finance",
                    source_type="smb",
                    source_location="//server/share",
                    auth_mode="password",
                    secret_reference="/run/secrets/finance",
                )
            )

        sent = request.call_args.args[0]
        payload = json.loads(sent.data.decode("utf-8"))
        self.assertEqual(sent.full_url, "http://rokorag:8000/crawl/storage-sources")
        self.assertEqual(payload["secret_reference"], "/run/secrets/finance")
        self.assertNotIn("password", payload)
        self.assertNotIn("source_key", payload)
        self.assertEqual(source.source_id, "source-1")

    def test_api_error_extracts_detail_without_exposing_json_envelope(self) -> None:
        """
        GIVEN the indexing console case configured with error.
        WHEN _error_detail() runs.
        THEN _error_detail() equals 'The watched folder is unavailable.'.
        """
        error = HTTPError(
            "http://rokorag:8000/crawl/mount-identity",
            422,
            "Unprocessable Entity",
            {},
            BytesIO(b'{"detail":"The watched folder is unavailable."}'),
        )

        self.assertEqual(_error_detail(error), "The watched folder is unavailable.")


class IndexJobRefreshTests(unittest.TestCase):
    def test_clear_counters_refreshes_overview(self):
        """
        GIVEN the indexing console fixtures used by this case.
        WHEN clear_completed_index_counters() runs.
        THEN clear counters refreshes overview.
        """
        with patch('console.main.indexing_service') as service, patch('console.main.indexing_overview') as overview:
            request=Mock()
            clear_completed_index_counters(request)
        service.return_value.clear_completed_counters.assert_called_once_with()
        overview.assert_called_once_with(request,error='')

    def test_overview_uses_one_snapshot(self):
        """
        GIVEN the indexing console fixtures used by this case.
        WHEN indexing_overview() runs.
        THEN overview uses one snapshot.
        """
        service=Mock()
        service.overview.return_value={'folders':[], 'totals':{}}
        service.storage_sources.return_value=[]
        with patch('console.main.indexing_service',return_value=service), \
             patch('console.main.embedding_profile_service') as profile, \
             patch('console.main.templates.TemplateResponse') as render:
            profile.return_value.get_active_route.return_value=object()
            indexing_overview(Mock())
        service.overview.assert_called_once()
        service.storage_sources.assert_called_once()
        self.assertEqual(render.call_args.kwargs['context']['folders'],[])

    def test_overview_combines_folder_and_location_readiness(self):
        """
        GIVEN the indexing console case configured with folder and source.
        WHEN indexing_overview() runs.
        THEN [item['message'] for item in blockers] equals ['Access denied.'] and
          service.overview receives the expected call.
        """
        folder = {'folder_id':'11111111-1111-1111-1111-111111111111',
                  'source_id':'22222222-2222-2222-2222-222222222222',
                  'folder_path':'Reports', 'is_active':True, 'folder_enabled':True}
        source = StorageSourceResult(source_id=folder['source_id'], display_name='Reports drive',
                                     source_type='local_ntfs', source_location='D:/Reports',
                                     watched_folder_count=1, health_status='unavailable',
                                     health_message='Access denied.', lifecycle='Disconnected', can_browse=False)
        service = Mock()
        service.overview.return_value = {'folders':[folder], 'totals':{}}
        service.storage_sources.return_value = [source]
        with patch('console.main.indexing_service', return_value=service), \
             patch('console.main.embedding_profile_service') as profile, \
             patch('console.main.templates.TemplateResponse') as render:
            profile.return_value.get_active_route.return_value = object()
            indexing_overview(Mock())
        blockers = render.call_args.kwargs['context']['folders'][0]['blockers']
        self.assertEqual([item['message'] for item in blockers], ['Access denied.'])
        service.overview.assert_called_once()
        service.storage_sources.assert_called_once()
        self.assertNotIn('blockers', folder)

    def test_unavailable_source_inventory_fails_closed(self):
        """
        GIVEN the indexing console case configured with folder.
        WHEN indexing_overview() runs.
        THEN unavailable source inventory fails closed.
        """
        folder = {'folder_id':'11111111-1111-1111-1111-111111111111',
                  'source_id':'22222222-2222-2222-2222-222222222222',
                  'is_active':True, 'folder_enabled':True}
        service = Mock()
        service.overview.return_value = {'folders':[folder], 'totals':{}}
        service.storage_sources.side_effect = IndexingServiceError('Unavailable')
        with patch('console.main.indexing_service', return_value=service), \
             patch('console.main.embedding_profile_service') as profile, \
             patch('console.main.templates.TemplateResponse') as render:
            profile.return_value.get_active_route.return_value = object()
            indexing_overview(Mock())
        self.assertIn('status is unavailable', render.call_args.kwargs['context']['folders'][0]['blockers'][0]['message'])

    def test_overview_lists_all_preflight_issues_with_destinations(self):
        """
        GIVEN indexing console with destinations.
        WHEN render() runs.
        THEN overview lists all preflight issues with destinations.
        """
        folder = {'folder_id':'11111111-1111-1111-1111-111111111111',
                  'source_id':'22222222-2222-2222-2222-222222222222',
                  'folder_path':'Reports', 'is_active':False, 'folder_enabled':False}
        source = StorageSourceResult(source_id=folder['source_id'], display_name='Reports drive',
                                     source_type='local_ntfs', source_location='D:/Reports',
                                     watched_folder_count=1, health_status='unavailable',
                                     health_message='Access denied.', lifecycle='Disconnected', can_browse=False)
        blockers = indexing_blockers(folder, source, embedding_ready=False)
        self.assertEqual(len(blockers), 3)
        self.assertEqual([item['href'] for item in blockers], [
            '/admin/ai?tab=embeddings',
            '/admin/folders?edit_folder=' + folder['folder_id'],
            '/admin/folders#location-' + folder['source_id'],
        ])
        environment = Environment(loader=FileSystemLoader(Path(__file__).parents[1] / 'console/templates'),
                                  autoescape=select_autoescape(('html',)))
        html = environment.get_template('admin/partials/reindex_control.html').render(
            folder={**folder, 'blockers':blockers}, has_embedding_profile=False, result=None)
        self.assertIn('Resolve issues', html)
        self.assertEqual(html.count('border-pink-500 bg-pink-200'), 1)
        self.assertEqual(html.count('text-pink-950 hover:bg-pink-300'), 1)
        self.assertIn('Access denied.', html)
        self.assertEqual(html.count('data-index-blockers="index-blockers-' + folder['folder_id'] + '"'), 1)
        self.assertEqual(html.count('disabled\n'), 3)
        self.assertNotIn('hx-post="/admin/indexing/reindex/', html)
        self.assertNotIn('hx-post="/admin/indexing/folders/', html)

    def test_unknown_location_status_blocks_start_without_hiding_other_issues(self):
        """
        GIVEN the indexing console case configured with folder.
        WHEN indexing_blockers() runs.
        THEN unknown location status blocks start without hiding other issues.
        """
        folder = {'folder_id':'one', 'source_id':'two', 'is_active':True, 'folder_enabled':True}
        blockers = indexing_blockers(folder, None, embedding_ready=False,
                                     embedding_status_unknown=True)
        self.assertEqual(len(blockers), 2)
        self.assertIn('could not be checked', blockers[0]['message'])
        self.assertIn('status is unavailable', blockers[1]['message'])

    def test_disabled_location_has_its_own_destination(self):
        """
        GIVEN the indexing console case configured with folder and source.
        WHEN indexing_blockers() runs.
        THEN disabled location has its own destination.
        """
        folder = {'folder_id':'one', 'source_id':'two', 'is_active':False, 'folder_enabled':True}
        source = StorageSourceResult(source_id='two', display_name='Reports drive',
                                     source_type='local_ntfs', source_location='D:/Reports',
                                     watched_folder_count=1, health_status='healthy',
                                     health_message=None, lifecycle='Inactive', can_browse=False)
        blockers = indexing_blockers(folder, source, embedding_ready=True)
        self.assertEqual(blockers, [{'message':'The location is disabled.',
                                     'href':'/admin/folders#location-two',
                                     'link_text':'Open location settings'}])

    def test_cancel_targets_one_job_and_refreshes_overview(self):
        """
        GIVEN the indexing console fixtures used by this case.
        WHEN cancel_index_job() runs.
        THEN cancel targets one job and refreshes overview.
        """
        with patch('console.main.indexing_service') as service, \
             patch('console.main.indexing_overview') as overview:
            request=Mock()
            cancel_index_job(request,'one-job')
        service.return_value.cancel_job.assert_called_once_with(job_id='one-job')
        overview.assert_called_once_with(request,error='')


class ReindexControlTemplateTests(unittest.TestCase):
    def test_backoff_has_resume_and_keeps_new_runs_disabled(self):
        """
        GIVEN the indexing console fixtures used by this case.
        WHEN self.card() runs.
        THEN backoff has resume and keeps new runs disabled.
        """
        html = self.card(status='backoff', queued=100, completed=40)
        self.assertIn('Backing off', html)
        self.assertIn('Choose Resume to retry now', html)
        self.assertIn('/resume', html)
        self.assertIn('/cancel', html)
        self.assertIn('disabled', html)

    def test_paused_batch_has_resume_and_cancel(self):
        """
        GIVEN the indexing console fixtures used by this case.
        WHEN self.card() runs.
        THEN paused batch has resume and cancel.
        """
        html = self.card(status='paused', error='Cloud rate limit (429)', queued=100, completed=40)
        self.assertIn('/resume', html)
        self.assertIn('/cancel', html)
        self.assertIn('Cloud rate limit (429)', html)
        self.assertIn('disabled', html)

    def setUp(self):
        self.environment=Environment(loader=FileSystemLoader(Path(__file__).parents[1]/'console/templates'),autoescape=select_autoescape(('html',)))

    def card(self, *, active=True, ready=True, **job):
        return self.environment.get_template('admin/partials/reindex_control.html').render(
            folder={'folder_id':'folder-1','folder_path':'Reports','is_active':active},
            has_embedding_profile=ready, result=IndexingServiceTests.job_payload(**job) if job else None)

    def test_publication_shows_confirmed_submissions_and_completed_items(self):
        """GIVEN an unfinished scan WHEN workers have started THEN the card reports confirmed submissions and completions separately."""
        html = self.card(status='preparing', phase='publishing', discovered=1623, queued=1623, completed=3)
        self.assertIn('<strong>1623</strong> submitted · <strong>3</strong> processed', html)
        self.assertNotIn('role="progressbar"', html)

    def test_index_controls_have_their_own_page_and_one_overview_poll(self):
        """
        GIVEN the indexing console case configured with root and folders.
        WHEN page.count() runs.
        THEN 'activity-progress' is absent from folders and 'queue-status' is absent
          from folders.
        """
        root=Path(__file__).parents[1]/'console/templates/admin'
        folders=(root/'watched_folders.html').read_text()
        page=(root/'indexing.html').read_text()
        self.assertNotIn('activity-progress',folders)
        self.assertNotIn('queue-status',folders)
        self.assertNotIn('reindex-control',folders)
        self.assertIn('/admin/indexing/overview',page)
        self.assertIn('/static/indexing-folder-link.js',page)
        self.assertIn('/static/indexing-blockers.js',page)
        self.assertIn('id="indexing-blockers-dialog"',page)
        self.assertIn('hx-trigger="load, every 5s"',page)
        self.assertEqual(page.count('id="indexing-overview"'),1)

    def test_actions_are_folder_scoped_and_full_reindex_requires_confirmation(self):
        """
        GIVEN the indexing console fixtures used by this case.
        WHEN self.card() runs.
        THEN actions are folder scoped and full reindex requires confirmation.
        """
        html=self.card()
        self.assertNotIn('bg-pink-200',html)
        self.assertNotIn('Resolve issues',html)
        self.assertNotIn('data-index-blockers=',html)
        self.assertIn('border-blue-300 px-3 py-2 text-sm font-medium text-blue-700',html)
        self.assertIn('/admin/indexing/reindex/update?folder_id=folder-1',html)
        self.assertIn('/admin/indexing/reindex/full?folder_id=folder-1',html)
        self.assertIn('hx-confirm="Full re-index Reports?',html)
        self.assertIn('Not yet indexed',html)

    def test_active_job_has_cancel_and_disabled_start_buttons(self):
        """
        GIVEN the indexing console fixtures used by this case.
        WHEN self.card() runs.
        THEN active job has cancel and disabled start buttons.
        """
        html=self.card(status='running',queued=100,completed=40)
        self.assertIn('/cancel',html)
        self.assertNotIn('Resolve issues',html)
        self.assertIn('Processed <strong>40</strong>',html)
        self.assertNotIn('every 2s',html)
        self.assertEqual(html.count('disabled\n'),3)

    def test_inactive_folder_and_missing_embedding_profile_disable_start(self):
        """
        GIVEN the indexing console fixtures used by this case.
        WHEN html.count() runs.
        THEN html.count() equals 3.
        """
        for options in ({'active':False},{'ready':False}):
            html=self.card(**options)
            self.assertEqual(html.count('disabled\n'),3)

    def test_completed_failures_and_live_issues_have_correct_status(self):
        """
        GIVEN the indexing console fixtures used by this case.
        WHEN self.card() runs.
        THEN 'Completed with failures' appears in html and 'Job error' appears in html.
        """
        html=self.card(status='failed',failed=2,error='Scan stopped')
        self.assertIn('Completed with failures',html)
        self.assertIn('Job error',html)
        self.assertIn('Scan stopped',html)
        self.assertIn('View indexing issues',html)
        running=self.card(status='running',unsupported=2)
        self.assertNotIn('Completed with',running)

    def test_issue_panels_preserve_state_with_unique_job_run_targets(self):
        """
        GIVEN indexing console with unique job run targets.
        WHEN self.card() runs.
        THEN issue panels preserve state with unique job run targets.
        """
        html=self.card(status='running',failed=100,run_number=2)
        job='11111111-1111-1111-1111-111111111111'
        self.assertIn('hx-preserve',html)
        self.assertIn(f'hx-target="#bulk-job-failure-details-{job}-2"',html)
        self.assertIn('View indexing issues',html)

    def test_file_failures_only_tint_the_failed_tile(self):
        """
        GIVEN the indexing console fixtures used by this case.
        WHEN self.card() runs.
        THEN 'border border-slate-200' appears in html and 'class="p-4 bg-slate-50"'
          appears in html.
        """
        for status in ('running', 'failed', 'completed'):
            html=self.card(status=status,failed=58,queued=100,completed=80)
            self.assertIn('border border-slate-200',html)
            self.assertIn('class="p-4 bg-slate-50"',html)
            self.assertEqual(html.count('bg-red-100'),1)
            self.assertNotIn('bg-red-50',html)
            self.assertNotIn('bg-red-500',html)
            self.assertIn('>58</dd>',html)
            if status == 'running':
                self.assertIn('h-full rounded-full bg-blue-600',html)

    def test_issue_label_is_stable_as_live_count_grows(self):
        """
        GIVEN the indexing console fixtures used by this case.
        WHEN self.card() runs.
        THEN issue label is stable as live count grows.
        """
        for count in (1,58):
            html=self.card(status='running',failed=count)
            self.assertIn(f'{count} require attention.',html)
            self.assertIn('View indexing issues',html)
            self.assertIn('Hide indexing issues',html)
            self.assertNotIn(f'View {count}',html)

    def test_overview_totals_and_folder_sections_survive_refresh(self):
        """
        GIVEN the indexing console case configured with folders and totals.
        WHEN render() runs.
        THEN 'Latest job totals' appears in html and 'folder-job-1' appears in html.
        """
        folders=[{'folder_id':str(n),'folder_path':f'Folder {n}','source_name':'Source','is_active':True,
                  'job':IndexingServiceTests.job_payload(job_id=f'job-{n}',indexed=n,status='completed')} for n in (1,2)]
        totals=dict.fromkeys(('discovered','queued','completed','indexed','unchanged','no_text','skipped','unsupported','deleted','failed'),0)
        totals['indexed']=3
        html=self.environment.get_template('admin/partials/indexing_overview.html').render(folders=folders,totals=totals,has_embedding_profile=True,error='')
        self.assertIn('Latest job totals',html)
        self.assertIn('folder-job-1',html)
        self.assertIn('folder-job-2',html)
        self.assertIn('id="folder-job-1" tabindex="-1"',html)
        self.assertIn('>3</dd>',html)
        self.assertEqual(html.count('No Text'),3)
        self.assertEqual(html.count('Other skipped'),3)

    def test_failure_sample_is_fixed_at_fifty_and_links_to_signoz(self) -> None:
        """
        GIVEN the indexing console case configured with template root and environment.
        WHEN render() runs.
        THEN failure sample is fixed at fifty and links to signoz.
        """
        template_root = Path(__file__).parents[1] / "console" / "templates"
        environment = Environment(loader=FileSystemLoader(template_root))
        failures = type(
            "FailurePage",
            (),
            {
                "job_id": "job-1",
                "total": 20_000,
                "limit": 50,
                "offset": 0,
                "items": [
                    type(
                        "Failure",
                        (),
                        {
                            "operation": "upsert",
                            "file_path": "/data/broken.pdf",
                            "disposition": "failed",
                            "error": "parser unavailable",
                        },
                    )()
                ],
            },
        )()

        rendered = environment.get_template(
            "admin/partials/index_failure_details.html"
        ).render(
            failures=failures,
            error="",
            signoz_url="http://localhost:18040",
        )

        self.assertIn("Showing 1 of 20000", rendered)
        self.assertIn("only the first 50 indexing issues", rendered)
        self.assertIn("http://localhost:18040", rendered)
        self.assertIn("job-1", rendered)
        self.assertNotIn("Load more failures", rendered)

    def test_unsupported_issue_identifies_missing_parser(self) -> None:
        """
        GIVEN the indexing console case configured with template root and environment.
        WHEN render() runs.
        THEN '>unsupported</span>' appears in rendered and '>index</span>' appears in
          rendered.
        """
        template_root = Path(__file__).parents[1] / "console" / "templates"
        environment = Environment(loader=FileSystemLoader(template_root))
        issues = type(
            "FailurePage",
            (),
            {
                "job_id": "job-1",
                "total": 1,
                "limit": 50,
                "offset": 0,
                "items": [
                    type(
                        "Issue",
                        (),
                        {
                            "operation": "upsert",
                            "file_path": "/data/legacy.ppt",
                            "disposition": "unsupported",
                            "error": "No configured parser supports this file type.",
                        },
                    )()
                ],
            },
        )()

        rendered = environment.get_template(
            "admin/partials/index_failure_details.html"
        ).render(
            failures=issues,
            error="",
            signoz_url="http://localhost:18040",
        )

        self.assertIn(">unsupported</span>", rendered)
        self.assertIn(">index</span>", rendered)
        self.assertNotIn(">upsert</span>", rendered)
        self.assertIn("/data/legacy.ppt", rendered)
        self.assertIn("No configured parser supports", rendered)


if __name__ == "__main__":
    unittest.main()
