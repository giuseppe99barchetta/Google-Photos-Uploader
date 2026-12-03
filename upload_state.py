"""Durable, single-worker upload queue. Keep this database on local storage."""

import json
import sqlite3
import time
from pathlib import Path
from threading import RLock

CURRENT_SCHEMA_VERSION = 2


class StateStore:
    def __init__(self, path, scope=None):
        self.db_path = str(path)
        self.lock = RLock()
        existed_before_open = (
            self.db_path != ':memory:'
            and Path(self.db_path).is_file()
            and Path(self.db_path).stat().st_size > 0
        )
        self.connection = sqlite3.connect(self.db_path, check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute('PRAGMA journal_mode=WAL')
        self.connection.execute('PRAGMA busy_timeout=5000')
        self.connection.execute('''CREATE TABLE IF NOT EXISTS jobs (
            path TEXT PRIMARY KEY, signature TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending', media_key TEXT,
            attempts INTEGER NOT NULL DEFAULT 0,
            next_attempt REAL NOT NULL DEFAULT 0, last_error TEXT
        )''')
        self.connection.execute('CREATE INDEX IF NOT EXISTS due_jobs ON jobs(status, next_attempt)')
        self.connection.execute('CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT)')
        self._run_migrations(backup_existing=existed_before_open)
        migrated = self.connection.execute(
            "SELECT value FROM metadata WHERE key='signature_fields'").fetchone()
        if migrated is None:
            with self.connection:
                # Signatures lost ctime; json.dumps keeps the string form that queries compare.
                for row in self.connection.execute('SELECT path, signature FROM jobs').fetchall():
                    fields = json.loads(row['signature'])
                    if len(fields) == 5:
                        self.connection.execute('UPDATE jobs SET signature=? WHERE path=?',
                                                (json.dumps(fields[:4]), row['path']))
                self.connection.execute("INSERT OR REPLACE INTO metadata VALUES ('signature_fields', '4')")
        if scope is not None:
            previous = self.connection.execute("SELECT value FROM metadata WHERE key='scope'").fetchone()
            with self.connection:
                if previous is None or previous['value'] != scope:
                    self.connection.execute('DELETE FROM jobs')
                    self.connection.execute("INSERT OR REPLACE INTO metadata VALUES ('scope', ?)", (scope,))
        self.connection.commit()

    def _get_metadata(self, key):
        row = self.connection.execute('SELECT value FROM metadata WHERE key=?', (key,)).fetchone()
        return str(row['value']) if row is not None and row['value'] is not None else None

    def _set_metadata(self, key, value):
        self.connection.execute('INSERT OR REPLACE INTO metadata(key, value) VALUES (?, ?)', (key, value))

    def _backup_database(self, from_version, to_version):
        if self.db_path == ':memory:':
            return None
        source = Path(self.db_path)
        if not source.is_file():
            return None
        timestamp = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())
        base_name = f'{source.stem}.backup-v{from_version}-to-v{to_version}-{timestamp}'
        backup_path = source.with_name(f'{base_name}{source.suffix}')
        suffix_index = 1
        while backup_path.exists():
            backup_path = source.with_name(f'{base_name}-{suffix_index}{source.suffix}')
            suffix_index += 1
        backup_conn = sqlite3.connect(str(backup_path))
        try:
            self.connection.backup(backup_conn)
        except Exception:
            backup_conn.close()
            backup_path.unlink(missing_ok=True)
            raise
        backup_conn.close()
        return backup_path

    def _run_migrations(self, backup_existing=False):
        raw_version = self._get_metadata('schema_version')
        current_version = int(raw_version) if raw_version and raw_version.isdigit() else 1
        if current_version >= CURRENT_SCHEMA_VERSION:
            return
        if backup_existing:
            self._backup_database(current_version, CURRENT_SCHEMA_VERSION)
        if current_version < 2:
            self._migrate_v1_to_v2()

    def _migrate_v1_to_v2(self):
        existing_columns = {
            row['name'] for row in self.connection.execute('PRAGMA table_info(jobs)').fetchall()
        }
        new_columns = [
            ('file_size', 'INTEGER NOT NULL DEFAULT 0'),
            ('file_ext', "TEXT NOT NULL DEFAULT ''"),
            ('created_at', 'REAL NOT NULL DEFAULT 0'),
            ('updated_at', 'REAL NOT NULL DEFAULT 0'),
            ('last_attempt_at', 'REAL'),
            ('completed_at', 'REAL'),
            ('upload_duration', 'REAL'),
            ('result_status', 'TEXT'),
        ]
        with self.connection:
            for col_name, col_def in new_columns:
                if col_name not in existing_columns:
                    self.connection.execute(f'ALTER TABLE jobs ADD COLUMN {col_name} {col_def}')
            self._set_metadata('schema_version', '2')

    def schema_version(self):
        with self.lock:
            raw = self._get_metadata('schema_version')
            return int(raw) if raw and raw.isdigit() else 1

    def enqueue(self, path, signature, file_size=None):
        """Return True when the job is pending afterwards."""
        serialized = json.dumps(signature)
        now = time.time()
        resolved_size = int(file_size) if file_size is not None else (
            int(signature[2]) if len(signature) >= 3 else 0
        )
        file_ext = Path(path).suffix.lower()
        with self.lock, self.connection:
            existing = self.connection.execute('SELECT * FROM jobs WHERE path=?', (str(path),)).fetchone()
            if existing and existing['signature'] == serialized:
                if existing['status'] == 'failed' and existing['next_attempt'] <= now:
                    self.connection.execute(
                        "UPDATE jobs SET status='pending', attempts=0, result_status=NULL, updated_at=?"
                        ' WHERE path=?',
                        (now, str(path)),
                    )
                    return True
                return existing['status'] == 'pending'
            self.connection.execute(
                '''INSERT INTO jobs(path, signature, file_size, file_ext, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(path) DO UPDATE SET
                       signature=excluded.signature,
                       status='pending',
                       media_key=NULL,
                       attempts=0,
                       next_attempt=0,
                       last_error=NULL,
                       result_status=NULL,
                       file_size=excluded.file_size,
                       file_ext=excluded.file_ext,
                       created_at=CASE WHEN jobs.created_at = 0 THEN excluded.created_at ELSE jobs.created_at END,
                       updated_at=excluded.updated_at''',
                (str(path), serialized, resolved_size, file_ext, now, now),
            )
            return True

    def next_jobs(self, limit=1):
        if limit < 1:
            raise ValueError('limit must be at least 1')
        with self.lock:
            rows = self.connection.execute(
                '''SELECT * FROM jobs
                   WHERE status='pending' AND next_attempt<=?
                   ORDER BY next_attempt, rowid LIMIT ?''',
                (time.time(), limit),
            ).fetchall()
            return [dict(row) for row in rows]

    def next_job(self):
        jobs = self.next_jobs(1)
        return jobs[0] if jobs else None

    def mark_uploaded(self, job, signature, media_key):
        serialized = json.dumps(signature)
        now = time.time()
        file_size = int(signature[2]) if len(signature) >= 3 else int(job.get('file_size') or 0)
        with self.lock, self.connection:
            cursor = self.connection.execute(
                '''UPDATE jobs SET signature=?, media_key=?, file_size=?,
                   attempts=0, next_attempt=0, last_error=NULL, last_attempt_at=?, updated_at=?
                   WHERE path=? AND status='pending' AND signature IN (?, ?)''',
                (serialized, media_key, file_size, now, now, job['path'], job['signature'], serialized),
            )
            return cursor.rowcount > 0

    def complete(self, path, signature, duration=None, result_status='uploaded'):
        now = time.time()
        with self.lock, self.connection:
            self.connection.execute(
                '''UPDATE jobs SET status='done', last_error=NULL, completed_at=?,
                   upload_duration=?, result_status=?, updated_at=?
                   WHERE path=? AND signature=?''',
                (now, duration, result_status, now, str(path), signature),
            )

    def fail(self, job, error, max_attempts, retry_base, retry_max):
        attempts = job['attempts'] + 1
        delay = min(retry_max, retry_base * 2 ** min(attempts - 1, 20))
        exhausted = attempts >= max_attempts
        now = time.time()
        with self.lock, self.connection:
            self.connection.execute(
                '''UPDATE jobs SET attempts=?, next_attempt=?, status=?, last_error=?,
                   last_attempt_at=?, updated_at=?, result_status=?
                   WHERE path=? AND signature=?''',
                (
                    attempts,
                    now + (retry_max if exhausted else delay),
                    'failed' if exhausted else 'pending',
                    type(error).__name__,
                    now,
                    now,
                    'failed' if exhausted else None,
                    job['path'],
                    job['signature'],
                ),
            )
        return attempts, retry_max if exhausted else delay, exhausted

    def get(self, path):
        with self.lock:
            row = self.connection.execute('SELECT * FROM jobs WHERE path=?', (str(path),)).fetchone()
            return dict(row) if row else None

    def close(self):
        with self.lock:
            self.connection.close()
