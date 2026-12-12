"""Durable, single-worker upload queue. Keep this database on local storage."""

import json
import sqlite3
import time
from threading import RLock


class StateStore:
    def __init__(self, path, scope=None):
        self.lock = RLock()
        self.connection = sqlite3.connect(str(path), check_same_thread=False)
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
                self.connection.execute("INSERT INTO metadata VALUES ('signature_fields', '4')")
        if scope is not None:
            previous = self.connection.execute("SELECT value FROM metadata WHERE key='scope'").fetchone()
            with self.connection:
                if previous is None or previous['value'] != scope:
                    self.connection.execute('DELETE FROM jobs')
                    self.connection.execute("INSERT OR REPLACE INTO metadata VALUES ('scope', ?)", (scope,))
        self.connection.commit()

    def enqueue(self, path, signature):
        """Return True when the job is pending afterwards."""
        signature = json.dumps(signature)
        with self.lock, self.connection:
            existing = self.connection.execute('SELECT * FROM jobs WHERE path=?', (str(path),)).fetchone()
            if existing and existing['signature'] == signature:
                if existing['status'] == 'failed' and existing['next_attempt'] <= time.time():
                    self.connection.execute(
                        "UPDATE jobs SET status='pending', attempts=0 WHERE path=?", (str(path),))
                    return True
                return existing['status'] == 'pending'
            self.connection.execute('''INSERT INTO jobs(path, signature) VALUES (?, ?)
                ON CONFLICT(path) DO UPDATE SET signature=excluded.signature,
                status='pending', media_key=NULL, attempts=0, next_attempt=0, last_error=NULL''',
                (str(path), signature))
            return True

    def next_jobs(self, limit=1):
        if limit < 1:
            raise ValueError('limit must be at least 1')
        with self.lock:
            rows = self.connection.execute('''SELECT * FROM jobs
                WHERE status='pending' AND next_attempt<=? ORDER BY next_attempt, rowid LIMIT ?''',
                (time.time(), limit)).fetchall()
            return [dict(row) for row in rows]

    def next_job(self):
        jobs = self.next_jobs(1)
        return jobs[0] if jobs else None

    def mark_uploaded(self, job, signature, media_key):
        signature = json.dumps(signature)
        with self.lock, self.connection:
            cursor = self.connection.execute('''UPDATE jobs SET signature=?, media_key=?,
                attempts=0, next_attempt=0, last_error=NULL
                WHERE path=? AND status='pending' AND signature IN (?, ?)''',
                (signature, media_key, job['path'], job['signature'], signature))
            return cursor.rowcount > 0

    def complete(self, path, signature):
        with self.lock, self.connection:
            self.connection.execute("UPDATE jobs SET status='done', last_error=NULL WHERE path=? AND signature=?",
                                    (str(path), signature))

    def remove(self, path, signature):
        with self.lock, self.connection:
            self.connection.execute(
                'DELETE FROM jobs WHERE path=? AND signature=? AND media_key IS NULL',
                (str(path), signature))

    def fail(self, job, error, max_attempts, retry_base, retry_max):
        attempts = job['attempts'] + 1
        delay = min(retry_max, retry_base * 2 ** min(attempts - 1, 20))
        exhausted = attempts >= max_attempts
        with self.lock, self.connection:
            self.connection.execute('''UPDATE jobs SET attempts=?, next_attempt=?,
                status=?, last_error=? WHERE path=? AND signature=?''',
                (attempts, time.time() + (retry_max if exhausted else delay),
                 'failed' if exhausted else 'pending', type(error).__name__, job['path'], job['signature']))
        return attempts, retry_max if exhausted else delay, exhausted

    def get(self, path):
        with self.lock:
            row = self.connection.execute('SELECT * FROM jobs WHERE path=?', (str(path),)).fetchone()
            return dict(row) if row else None

    def close(self):
        with self.lock:
            self.connection.close()
