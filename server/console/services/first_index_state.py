"""Persist installation-wide Console onboarding in PostgreSQL.

read_state reconciles the first full job with its durable result. edit_state
serializes administrator submissions so stale tabs cannot repeat side effects.
"""
import os
from contextlib import contextmanager
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb

PIPELINE = ('embedding', 'provider', 'model', 'download', 'docling', 'review')


class StaleStep(ValueError):
    """Signal that a form revision has already been processed and the client should reload."""


def probe_stage(attempt):
    """Read the stage of one probe UUID without taking the wizard submission lock."""
    with psycopg.connect(os.environ['DATABASE_URL']) as conn:
        row = conn.execute('SELECT stage FROM indexing.first_index_probe_progress WHERE attempt=%s', (attempt,)).fetchone()
        return row[0] if row else None


def pipeline_signature(conn):
    """Return the active model, deployment revision and parsing choices for detecting out-of-wizard edits."""
    return conn.execute("""
        SELECT jsonb_build_array(
            (SELECT to_jsonb(p) FROM ai.embedding_profiles p WHERE p.is_default AND p.is_active),
            (SELECT d.revision FROM ai.model_deployments d JOIN ai.embedding_profiles p
                ON d.id::text=p.bifrost_model_id WHERE p.is_active AND p.is_default),
            (SELECT jsonb_object_agg(setting_key, setting_value) FROM admin.settings
                WHERE setting_key IN ('docling_do_ocr','docling_timeout_seconds','docling_transcribe_audio',
                                      'docling_enrichment_code','docling_enrichment_formula')))
    """).fetchone()[0]


def read_state():
    """Return step, revision and non-secret choices; retire a successful full job even after logout."""
    with psycopg.connect(os.environ['DATABASE_URL']) as conn:
        row = conn.execute('SELECT step, revision, choices FROM indexing.first_index_setup').fetchone()
        step, revision, choices = row
        if step in ('index', 'progress'):
            job = conn.execute("""SELECT CASE
                                 WHEN status IN ('queued','preparing','running') AND provider_paused THEN 'paused'
                                 WHEN status IN ('queued','preparing','running') AND retry_after_at > now() THEN 'backoff'
                                 ELSE status END, indexed_count FROM indexing.bulk_index_jobs
                                 WHERE id=%s AND folder_id=%s AND mode=%s""",
                               (choices['job'], choices['folder'], 'force')).fetchone()
            if job:
                target = 'complete' if job[0] == 'completed' else 'progress'
                if step != target:
                    choices['indexed'] = job[1]
                    result = conn.execute("UPDATE indexing.first_index_setup SET step=%s, choices=%s, revision=revision+1 WHERE revision=%s",
                                          (target, Jsonb(choices), revision))
                    if result.rowcount:
                        return target, revision + 1, {**choices, 'job_status': job[0], 'just_completed': target == 'complete'}
                    return conn.execute('SELECT step, revision, choices FROM indexing.first_index_setup').fetchone()
                if target == 'progress':
                    return step, revision, {**choices, 'job_status': job[0], 'indexed': job[1]}
        if step in ('location', 'folder', 'schedule', 'index') and pipeline_signature(conn) != choices['verified']:
            conn.execute("UPDATE indexing.first_index_setup SET step='review', revision=revision+1 WHERE revision=%s", (revision,))
            return conn.execute('SELECT step, revision, choices FROM indexing.first_index_setup').fetchone()
        if step == 'schedule':
            # Schedule writes use the regular editor. Recover even if the browser
            # closed after the save and before its HTMX success event was delivered.
            saved = conn.execute('SELECT 1 FROM indexing.sync_schedules WHERE folder_id=%s AND updated_at >= %s',
                                 (choices['folder'], choices['schedule_opened'])).fetchone()
            if saved:
                choices.update(scheduled=True, job=str(uuid4()))
                conn.execute("UPDATE indexing.first_index_setup SET step='index', choices=%s,revision=revision+1 WHERE revision=%s",
                             (Jsonb(choices), revision))
                return conn.execute('SELECT step, revision, choices FROM indexing.first_index_setup').fetchone()
        return row


@contextmanager
def edit_state(revision):
    """Yield a locked (connection, step, choices) tuple, rejecting stale revisions before external calls."""
    with psycopg.connect(os.environ['DATABASE_URL']) as conn:
        step, current, choices = conn.execute('SELECT step, revision, choices FROM indexing.first_index_setup FOR UPDATE').fetchone()
        if current != revision or step == 'complete':
            raise StaleStep('Setup has advanced. Review the current step.')
        yield conn, step, choices


def advance(conn, step, choices):
    """Commit a new step and its non-secret selections as part of the caller's transaction."""
    if step == 'schedule':
        choices['schedule_opened'] = conn.execute('SELECT clock_timestamp()').fetchone()[0].isoformat()
    conn.execute('UPDATE indexing.first_index_setup SET step=%s, choices=%s, revision=revision+1', (step, Jsonb(choices)))


def gated_path(path):
    """Identify Console location, watched-folder and indexing actions that require a verified pipeline."""
    return any(path == root or path.startswith(root + '/') for root in
               ('/admin/storage-sources', '/admin/folders', '/admin/indexing'))
