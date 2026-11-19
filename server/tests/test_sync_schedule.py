# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

import unittest
from datetime import datetime, timedelta, timezone
from shared.sync_schedule import SyncSchedule

UTC=timezone.utc


class SyncScheduleTests(unittest.TestCase):
    def test_interval_is_anchored_not_based_on_completion(self):
        """
        GIVEN the sync schedule case configured with start.
        WHEN config.next_times() runs.
        THEN interval is anchored not based on completion.
        """
        start=datetime(2026,1,1,tzinfo=UTC)
        config=SyncSchedule(kind='interval',interval_minutes=90)
        self.assertEqual(config.next_times(start+timedelta(hours=5),anchor=start,count=1),[start+timedelta(hours=6)])

    def test_short_schedule_warning(self):
        """
        GIVEN the sync schedule fixtures used by this case.
        WHEN bool() runs.
        THEN bool() equals minutes < 10 and bool() equals frequent.
        """
        for minutes in (1,9,10,60):
            self.assertEqual(bool(SyncSchedule(kind='interval',interval_minutes=minutes).preview()['warning']),minutes<10)
        for expression, frequent in [('*/5 * * * *',True),('*/10 * * * *',False),
                                     ('0,59 * * * *',True),('0,59 0 * * *',False),
                                     ('0,5 2 1 * *',True),('0 2 * * *',False)]:
            with self.subTest(expression=expression):
                self.assertEqual(bool(SyncSchedule(kind='cron',expression=expression).preview()['warning']),frequent)

    def test_invalid_and_nonstandard_cron(self):
        """
        GIVEN the sync schedule fixtures used by this case.
        WHEN the test evaluates the prepared state.
        THEN ValueError is raised.
        """
        for expression in ('* * * * * *','61 * * * *','0 0 30 2 *','@daily','H * * * *','0 0 L * *'):
            with self.subTest(expression=expression),self.assertRaises(ValueError):
                SyncSchedule(kind='cron',expression=expression)

    def test_invalid_timezone_and_empty_weekdays(self):
        """
        GIVEN the sync schedule fixtures used by this case.
        WHEN the test evaluates the prepared state.
        THEN ValueError is raised.
        """
        for values in ({'timezone':'Not/AZone'},{'kind':'weekly','weekdays':[]}):
            with self.assertRaises(ValueError): SyncSchedule(**values)

    def test_monthly_skips_short_month(self):
        """
        GIVEN the sync schedule fixtures used by this case.
        WHEN config.next_times() runs.
        THEN monthly skips short month.
        """
        config=SyncSchedule(kind='monthly',day=31,time='12:00')
        times=config.next_times(datetime(2026,1,31,13,tzinfo=UTC),count=2)
        self.assertEqual([(t.month,t.day) for t in times],[(3,31),(5,31)])

    def test_weekday_selection(self):
        """
        GIVEN the sync schedule case configured with times.
        WHEN t.weekday() runs.
        THEN [t.weekday() for t in times] equals [4, 0].
        """
        config=SyncSchedule(kind='weekly',weekdays=[1,5],time='12:00')
        times=config.next_times(datetime(2026,9,14,13,tzinfo=UTC),count=2)
        self.assertEqual([t.weekday() for t in times],[4,0])

    def test_dst_gap_is_skipped_and_fold_runs_once(self):
        """
        GIVEN the sync schedule case configured with first.
        WHEN datetime() runs.
        THEN dst gap is skipped and fold runs once.
        """
        config=SyncSchedule(kind='daily',time='02:30',timezone='America/Los_Angeles')
        first=config.next_times(datetime(2026,3,8,8,tzinfo=UTC),count=1)[0]
        self.assertEqual(first,datetime(2026,3,9,9,30,tzinfo=UTC))
        config=SyncSchedule(kind='daily',time='01:30',timezone='America/Los_Angeles')
        first=config.next_times(datetime(2026,11,1,7,tzinfo=UTC),count=1)[0]
        second=config.next_times(first,count=1)[0]
        self.assertEqual(first,datetime(2026,11,1,8,30,tzinfo=UTC))
        self.assertEqual(second,datetime(2026,11,2,9,30,tzinfo=UTC))

    def test_minutely_cron_survives_dst_gap(self):
        """
        GIVEN the sync schedule fixtures used by this case.
        WHEN config.next_times() runs.
        THEN the expected value equals datetime().
        """
        config=SyncSchedule(kind='cron',expression='* * * * *',timezone='America/Los_Angeles')
        self.assertEqual(config.next_times(datetime(2026,3,8,9,59,tzinfo=UTC),count=1)[0],datetime(2026,3,8,10,tzinfo=UTC))


class ScheduleConsoleTests(unittest.IsolatedAsyncioTestCase):
    async def test_save_targets_selected_folder_and_refreshes_overview(self):
        """
        GIVEN the sync schedule case configured with folder and request.
        WHEN save_schedule_dialog() runs.
        THEN save targets selected folder and refreshes overview.
        """
        from unittest.mock import AsyncMock, Mock, patch
        from uuid import UUID
        from starlette.datastructures import FormData
        from console.main import save_schedule_dialog
        folder=UUID('11111111-1111-1111-1111-111111111111')
        request=Mock()
        request.form=AsyncMock(return_value=FormData({'kind':'interval','interval_minutes':'1','timezone':'UTC','enabled':'on'}))
        with patch('console.main.indexing_service') as service:
            response=await save_schedule_dialog(request,folder)
        self.assertEqual(response.headers['HX-Trigger'],'sync-schedule-changed')
        identifier,payload=service.return_value.sync_schedule.call_args.args
        self.assertEqual(identifier,folder)
        self.assertEqual(payload['interval_minutes'],1)
        self.assertTrue(payload['enabled'])

    async def test_invalid_form_does_not_save(self):
        """
        GIVEN the sync schedule case configured with request.
        WHEN save_schedule_dialog() runs.
        THEN invalid form does not save.
        """
        from unittest.mock import AsyncMock, Mock, patch
        from starlette.datastructures import FormData
        from console.main import save_schedule_dialog
        request=Mock()
        request.form=AsyncMock(return_value=FormData({'kind':'cron','expression':'bad','timezone':'UTC'}))
        with patch('console.main.indexing_service') as service, patch('console.main.schedule_dialog') as dialog:
            await save_schedule_dialog(request,'folder')
        service.assert_not_called()
        self.assertIn('five-field',dialog.call_args.args[3])
