"""Exercise start_index admission, durable job identity, and task dispatch.

Pytest uses in-memory collaborators and a confirmed audit fixture, so no real
database, broker, or Native service receives an indexing request.
"""
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from psycopg.errors import UniqueViolation
from app.services.index_start_service import IndexStartError, start_index
from shared.audit_context import AuditContext
from tests.console_auth_fixtures import confirmed_native_audit


@pytest.fixture
def services():
    jobs, scopes, profiles = Mock(), Mock(), Mock()
    scopes.get_scope.return_value = SimpleNamespace(roots=['root'])
    jobs.create.return_value = SimpleNamespace(job_id='job-id')
    with patch('app.services.index_start_service.TaskService') as tasks, confirmed_native_audit():
        yield jobs, scopes, profiles, tasks.return_value


def start(services, **options):
    jobs, scopes, profiles, _ = services
    return start_index('folder-id', jobs=jobs, scopes=scopes, profiles=profiles, **options)


def test_start_index_no_roots(services):
    """
    GIVEN an indexing request with no eligible roots.
    WHEN the service attempts to start a job.
    THEN it raises an indexing error.
    """
    jobs, scopes, profiles, tasks = services
    scopes.get_scope.return_value.roots = []
    with pytest.raises(IndexStartError, match='Add and activate at least one watched folder') as error:
        start(services)
    assert error.value.status_code == 409
    profiles.get_active_profile.assert_not_called()
    jobs.create.assert_not_called()
    tasks.start_bulk_index.assert_not_called()


def test_start_index_no_profile(services):
    """
    GIVEN an indexing request with eligible roots and no active embedding profile.
    WHEN the service attempts to start a job.
    THEN it raises an indexing error.
    """
    jobs, _, profiles, tasks = services
    profiles.get_active_profile.side_effect = RuntimeError('No active profile')
    with pytest.raises(IndexStartError, match='Configure and activate a default embedding profile'):
        start(services)
    jobs.create.assert_not_called()
    tasks.start_bulk_index.assert_not_called()


@pytest.mark.parametrize('duplicate', [False, True])
def test_start_index_job_creation_failure(services, duplicate):
    """
    GIVEN job creation that raises either a duplicate error or an unexpected service
      error.
    WHEN the service starts an indexing request.
    THEN it distinguishes the duplicate from the unexpected failure.
    """
    jobs, _, _, tasks = services
    failure = UniqueViolation('duplicate') if duplicate else RuntimeError('Job creation failed')
    jobs.create.side_effect = failure
    with pytest.raises(IndexStartError if duplicate else RuntimeError) as error:
        start(services)
    if duplicate:
        assert error.value.status_code == 409
        assert 'already has an active indexing job' in str(error.value)
    else:
        assert error.value is failure
    jobs.fail.assert_not_called()
    tasks.start_bulk_index.assert_not_called()


def test_start_index_task_publishing_fails(services):
    """
    GIVEN an indexing job that was created successfully.
    WHEN publishing the task fails.
    THEN the indexing start operation surfaces the publishing failure.
    """
    jobs, _, _, tasks = services
    tasks.start_bulk_index.side_effect = RuntimeError('Task publishing failed')
    with pytest.raises(IndexStartError, match='Task publishing failed') as error:
        start(services)
    assert error.value.status_code == 503
    jobs.fail.assert_called_once_with('job-id', 'Task publishing failed')
    jobs.get.assert_not_called()


@pytest.mark.parametrize('force,retry,roots', [(False, False, ['root']),
    (True, False, ['root']), (False, True, ['root']), (False, False, ['one', 'two', 'three'])])
def test_start_index_dispatches_and_returns_current_job(services, force, retry, roots):
    """
    GIVEN a valid indexing scope and embedding profile with the selected force and retry
      options.
    WHEN the service starts the job.
    THEN it dispatches the work and returns the current job record.
    """
    jobs, scopes, profiles, tasks = services
    scopes.get_scope.return_value.roots = roots
    context = AuditContext.system()
    assert start(services, force_reindex=force, retry_incomplete=retry,
                 audit_context=context) is jobs.get.return_value
    scopes.get_scope.assert_called_once_with(folder_id='folder-id')
    profiles.get_active_profile.assert_called_once_with()
    jobs.create.assert_called_once_with(scopes.get_scope.return_value, force_reindex=force,
                                       folder_id='folder-id', retry_incomplete=retry, audit_context=context,
                                       job_id=None)
    tasks.start_bulk_index.assert_called_once_with(jobs.create.return_value)
    jobs.get.assert_called_once_with('job-id')
    jobs.fail.assert_not_called()


def test_retry_returns_the_reserved_full_job(services):
    """GIVEN a full index accepted before disconnect WHEN its ID is retried THEN return that same job without republishing."""
    jobs, _, _, tasks = services
    reserved = SimpleNamespace(job_id='first-full-index', status='running')
    jobs.get.return_value = reserved
    assert start(services, force_reindex=True, job_id=reserved.job_id) is reserved
    tasks.start_bulk_index.assert_not_called()
