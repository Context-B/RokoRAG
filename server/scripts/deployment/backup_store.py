"""Private, durable host-side job state independent of application PostgreSQL."""
import json
import os
from pathlib import Path
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone


def timestamp():
    return datetime.now(timezone.utc).isoformat()


class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, mode=0o700, exist_ok=True)
        if self.root.is_symlink():
            raise ValueError('Backup state directory must not be a symbolic link.')
        os.chmod(self.root, 0o700)
        self.path = self.root / 'manager.sqlite3'
        if self.path.is_symlink():
            raise ValueError('Backup state must not be a symbolic link.')
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        os.chmod(self.path, 0o600)
        with self.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS documents (name TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, action TEXT NOT NULL, payload TEXT NOT NULL,
                    state TEXT NOT NULL, stage TEXT NOT NULL, created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL, message TEXT NOT NULL, audit_context TEXT);
                CREATE UNIQUE INDEX IF NOT EXISTS one_active_job ON jobs ((1))
                    WHERE state IN ('queued', 'running');
            ''')
            # Console and worker can open an upgraded job store concurrently on first use.
            db.execute('BEGIN IMMEDIATE')
            if 'audit_context' not in {row[1] for row in db.execute('PRAGMA table_info(jobs)')}:
                db.execute('ALTER TABLE jobs ADD COLUMN audit_context TEXT')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute('PRAGMA secure_delete=ON')
            with db:
                yield db
        finally:
            db.close()

    def get(self, name, default=None):
        with self.connect() as db:
            row = db.execute('SELECT value FROM documents WHERE name=?', (name,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, name, value):
        with self.connect() as db:
            db.execute('INSERT INTO documents VALUES (?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value',
                       (name, json.dumps(value)))

    def enqueue(self, action, payload, *, audit_context=None, mark_attempt=False):
        """Admit one job, optionally advancing the scheduler's attempt clock in the same transaction."""
        identity, now = uuid.uuid4().hex, timestamp()
        try:
            with self.connect() as db:
                db.execute('INSERT INTO jobs (id,action,payload,state,stage,created_at,updated_at,message,audit_context) '
                           'VALUES (?,?,?,\'queued\',\'pending\',?,?,?,?)',
                           (identity, action, json.dumps(payload), now, now, 'Waiting to start.',
                            json.dumps(audit_context.snapshot()) if audit_context else None))
                if mark_attempt:
                    db.execute("INSERT OR REPLACE INTO documents VALUES ('last_attempt',?)", (json.dumps(now),))
        except sqlite3.IntegrityError:
            raise ValueError('Another backup operation is in progress.') from None
        return identity

    def audit_context(self, identity):
        from shared.audit_context import AuditContext
        with self.connect() as db:
            row = db.execute('SELECT audit_context FROM jobs WHERE id=?', (identity,)).fetchone()
        return AuditContext(**json.loads(row[0])) if row and row[0] else AuditContext.unavailable()

    def active(self):
        with self.connect() as db:
            row = db.execute("SELECT * FROM jobs WHERE state IN ('queued','running')").fetchone()
        if not row:
            return None
        job = dict(row)
        job['payload'] = json.loads(job['payload'])
        return job

    def progress(self, identity, stage, message, state='running', *, documents=None):
        """Commit a job transition and its associated delivery metadata in one SQLite transaction."""
        if state not in {'running', 'completed', 'failed'}:
            raise ValueError('Invalid backup job state.')
        with self.connect() as db:
            for name, value in (documents or {}).items():
                db.execute('INSERT INTO documents VALUES (?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value',
                           (name, json.dumps(value)))
            db.execute('UPDATE jobs SET state=?,stage=?,message=?,updated_at=? WHERE id=?',
                       (state, stage, message, timestamp(), identity))
            if state in {'completed', 'failed'}:
                # Job history must not retain configuration passwords.
                db.execute("UPDATE jobs SET payload='{}' WHERE id=?", (identity,))

    def latest(self):
        with self.connect() as db:
            row = db.execute('SELECT id,action,state,stage,created_at,updated_at,message FROM jobs '
                             'ORDER BY created_at DESC LIMIT 1').fetchone()
        return dict(row) if row else {}
