# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import unittest
import os
from types import SimpleNamespace
from unittest.mock import Mock,patch
from uuid import uuid4
import psycopg
from jinja2 import Environment,FileSystemLoader,select_autoescape
from app.services.activity_progress_service import ActivityProgress, recent_activity_progress

class ActivityProgressTests(unittest.TestCase):
    def test_live_rows_are_limited_by_pipeline_configuration(self):
        """
        GIVEN the activity progress fixtures used by this case.
        WHEN recent_activity_progress() runs.
        THEN live rows are limited by pipeline configuration.
        """
        for count in (4, 16, 32):
            with self.subTest(pipelines=count), \
                    patch.dict(os.environ, PIPELINE_QUEUE_COUNT=str(count)), \
                    patch('app.services.activity_progress_service.psycopg.connect') as connect:
                connection = connect.return_value.__enter__.return_value
                connection.execute.return_value.fetchall.return_value = []
                self.assertEqual(recent_activity_progress(), {'items': []})
                query, parameters = connection.execute.call_args.args
                self.assertIn('LIMIT %s', query)
                self.assertEqual(parameters, (count,))

    def test_migration_versions_are_unique_within_each_schema(self):
        """
        GIVEN the activity progress fixtures used by this case.
        WHEN int() runs.
        THEN migration versions are unique within each schema.
        """
        from pathlib import Path
        for schema in Path('deployment/sql/migrations').iterdir():
            if schema.is_dir():
                versions=[int(p.name.split('_',1)[0]) for p in schema.glob('*.sql')]
                self.assertEqual(len(versions),len(set(versions)),schema.name)

    def test_cancelled_attempt_cannot_be_reported_as_running_by_late_thread(self):
        """
        GIVEN the activity progress case configured with p.
        WHEN p.touch() runs.
        THEN cancelled attempt cannot be reported as running by late thread.
        """
        p=ActivityProgress({}, {'file_path':'test'})
        p.report({'stage':'Parsing','parser':'docling'})
        p.report({'stage':'Cancelled'})
        p.report({'stage':'Embedding'})
        self.assertEqual(p.touch()['stage'],'Cancelled')

    def test_telemetry_database_failure_does_not_fail_document_work(self):
        """
        GIVEN the activity progress case configured with p.
        WHEN p.report() runs.
        THEN telemetry database failure does not fail document work.
        """
        p=ActivityProgress({'workflow_id':'w'}, {'file_path':'test'})
        with patch('app.services.activity_progress_service.psycopg.connect',side_effect=psycopg.OperationalError('unavailable')):
            self.assertEqual(p.report({'stage':'Parsing'})['stage'],'Parsing')

    def test_stage_survives_chunk_only_heartbeat(self):
        """
        GIVEN the activity progress case configured with p.
        WHEN p.report() runs.
        THEN p.report() equals the expected value.
        """
        p=ActivityProgress({}, {'file_path':'test'})
        p.report({'stage':'Saving','chunk_count':2})
        self.assertEqual(p.report({'completed_chunks':1}),{'stage':'Saving','chunk_count':2,'completed_chunks':1})

    def test_panel_escapes_paths_and_shows_stale_stage(self):
        """
        GIVEN the activity progress case configured with template.
        WHEN template.render() runs.
        THEN panel escapes paths and shows stale stage.
        """
        template=Environment(loader=FileSystemLoader('console/templates'),autoescape=select_autoescape(['html'])).get_template('admin/partials/activity_progress.html')
        html=template.render(error='',items=[dict(file_path='<script>test</script>',bulk_job_id=None,attempt=2,
            stage='Parsing',parser='docling',stale=True,stage_seconds=125,elapsed_seconds=130,chunk_count=None)])
        self.assertIn('No recent update',html)
        self.assertIn('Last stage: Parsing',html)
        self.assertIn('2m 5s',html)
        self.assertNotIn('<script>',html)

if __name__=='__main__':unittest.main()
