import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from script_gphoto import FileProcessor
from upload_state import CURRENT_SCHEMA_VERSION, StateStore


class DurableQueueTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'photo.jpg'
        self.path.write_bytes(b'photo')
        self.database = Path(self.temp.name) / 'state.db'
        self.store = StateStore(self.database)
        self.addCleanup(lambda: self.store.close())
        self.client = Mock(upload=Mock(return_value={self.path.as_posix(): 'key'}))
        self.processor = FileProcessor(self.client, self.store, stable_seconds=0,
                                       retry_base=0, retry_max=0)

    def reopen(self):
        self.store.close()
        self.store = StateStore(self.database)
        self.processor.store = self.store

    def test_pending_work_survives_restart(self):
        self.processor.submit(self.path)
        self.reopen()
        self.processor.process_once()
        self.assertEqual(self.store.get(self.path)['status'], 'done')
        self.client.upload.assert_called_once()

    def test_completed_work_is_not_uploaded_after_restart(self):
        self.processor.submit(self.path)
        self.processor.process_once()
        self.reopen()
        self.processor.submit(self.path)
        self.assertFalse(self.processor.process_once())
        self.client.upload.assert_called_once()

    def test_network_failure_is_retried_without_deleting(self):
        self.client.upload.side_effect = [ConnectionError('offline'), {self.path.as_posix(): 'key'}]
        self.processor.submit(self.path)
        self.processor.process_once()
        self.assertTrue(self.path.exists())
        self.assertEqual(self.store.get(self.path)['attempts'], 1)
        self.processor.process_once()
        self.assertEqual(self.store.get(self.path)['status'], 'done')

    def test_retry_delay_does_not_block_other_ready_files(self):
        self.processor.retry_base = 5
        self.processor.retry_max = 60
        second = self.path.with_name('second.jpg')
        second.write_bytes(b'second photo')
        self.client.upload.side_effect = [ConnectionError('offline'),
                                          {second.as_posix(): 'second-key'},
                                          {self.path.as_posix(): 'first-key'}]
        with patch('upload_state.time.time', return_value=100):
            self.processor.submit(self.path)
            self.processor.process_once()
            self.processor.submit(second)
            self.processor.process_once()
            self.assertEqual(self.store.get(second)['status'], 'done')
            self.assertEqual(self.store.get(self.path)['next_attempt'], 105)
            self.assertFalse(self.processor.process_once())
        with patch('upload_state.time.time', return_value=105):
            self.processor.process_once()
            self.assertEqual(self.store.get(self.path)['status'], 'done')

    def test_cleanup_retry_does_not_upload_again_even_after_restart(self):
        self.processor.delete_after_upload = True
        self.processor.submit(self.path)
        with patch.object(Path, 'unlink', side_effect=PermissionError('locked')):
            self.processor.process_once()
        self.assertTrue(self.path.exists())
        self.assertEqual(self.store.get(self.path)['media_key'], 'key')
        self.reopen()
        self.processor.process_once()
        self.assertFalse(self.path.exists())
        self.client.upload.assert_called_once()

    def test_change_before_deferred_cleanup_keeps_file_and_requeues(self):
        self.processor.delete_after_upload = True
        self.processor.submit(self.path)
        with patch.object(Path, 'unlink', side_effect=PermissionError('locked')):
            self.processor.process_once()
        self.assertEqual(self.store.get(self.path)['media_key'], 'key')
        self.path.write_bytes(b'changed photo, not uploaded yet')
        self.reopen()
        self.processor.process_once()
        self.assertEqual(self.path.read_bytes(), b'changed photo, not uploaded yet')
        job = self.store.get(self.path)
        self.assertEqual(job['status'], 'pending')
        self.assertIsNone(job['media_key'])
        self.client.upload.assert_called_once()

    def write_old_signature(self, media_key, status):
        # Rows written before ctime was dropped carry a fifth signature field.
        info = self.path.lstat()
        old = [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
        with self.store.connection:
            self.store.connection.execute(
                'INSERT INTO jobs(path, signature, status, media_key) VALUES (?, ?, ?, ?)',
                (str(self.path.absolute()), json.dumps(old), status, media_key))
            # Simulate a database created before the migration marker existed.
            self.store.connection.execute("DELETE FROM metadata WHERE key='signature_fields'")
        self.reopen()

    def test_done_row_with_old_signature_is_not_uploaded_again(self):
        self.write_old_signature(None, 'done')
        self.processor.submit(self.path)
        self.assertFalse(self.processor.process_once())
        self.client.upload.assert_not_called()

    def test_cleanup_row_with_old_signature_keeps_its_confirmation(self):
        self.write_old_signature('key', 'pending')
        self.processor.submit(self.path)
        self.assertEqual(self.store.get(self.path)['media_key'], 'key')
        self.processor.delete_after_upload = True
        self.processor.process_once()
        self.assertFalse(self.path.exists())
        self.client.upload.assert_not_called()

    def test_hidden_jobs_from_older_versions_are_closed_without_upload_or_delete(self):
        from script_gphoto import file_signature
        hidden = Path(self.temp.name) / '#recycle' / 'old.jpg'
        hidden.parent.mkdir()
        hidden.write_bytes(b'deleted photo')
        apple = Path(self.temp.name) / '._photo.jpg'
        apple.write_bytes(b'resource fork')
        self.store.enqueue(hidden, file_signature(hidden))
        self.store.enqueue(apple, file_signature(apple))
        self.store.mark_uploaded(self.store.get(apple), file_signature(apple), 'key')
        self.reopen()
        self.processor.root = Path(self.temp.name).resolve()
        self.processor.delete_after_upload = True
        self.processor.process_once()
        self.processor.process_once()
        self.assertTrue(hidden.exists())
        self.assertTrue(apple.exists())
        self.assertEqual(self.store.get(hidden)['status'], 'done')
        self.assertEqual(self.store.get(apple)['status'], 'done')
        self.client.upload.assert_not_called()

    def test_replacement_after_confirmation_is_retained_and_requeued(self):
        self.processor.delete_after_upload = True
        original_mark = self.store.mark_uploaded

        def mark_then_replace(job, signature, key):
            marked = original_mark(job, signature, key)
            self.path.write_bytes(b'new photo not yet uploaded')
            self.processor.submit(self.path)
            return marked

        self.processor.submit(self.path)
        with patch.object(self.store, 'mark_uploaded', side_effect=mark_then_replace):
            self.processor.process_once()
        self.assertEqual(self.path.read_bytes(), b'new photo not yet uploaded')
        job = self.store.get(self.path)
        self.assertIsNone(job['media_key'])
        self.assertEqual(job['status'], 'pending')

    def test_exhausted_job_is_reactivated_by_reconciliation(self):
        self.processor.max_attempts = 1
        self.client.upload.side_effect = ConnectionError('offline')
        self.processor.submit(self.path)
        self.processor.process_once()
        self.assertEqual(self.store.get(self.path)['status'], 'failed')
        self.processor.submit(self.path)
        self.assertEqual(self.store.get(self.path)['status'], 'pending')

    def test_new_scope_requires_fresh_confirmation(self):
        self.store.close()
        self.store = StateStore(self.database, scope='account-one')
        self.processor.store = self.store
        self.processor.submit(self.path)
        self.processor.process_once()
        self.store.close()
        self.store = StateStore(self.database, scope='account-two')
        self.processor.store = self.store
        self.processor.submit(self.path)
        self.processor.process_once()
        self.assertEqual(self.client.upload.call_count, 2)

    def test_pending_cleanup_cannot_delete_outside_watched_root(self):
        self.processor.submit(self.path)
        job = self.store.next_job()
        from script_gphoto import file_signature
        self.store.mark_uploaded(job, file_signature(self.path), 'key')
        self.processor.root = self.path.parent / 'different-root'
        self.processor.delete_after_upload = True
        self.processor.process_once()
        self.assertTrue(self.path.exists())
        self.client.upload.assert_not_called()

    def test_fresh_database_starts_at_current_schema_without_backup(self):
        self.assertEqual(self.store.schema_version(), CURRENT_SCHEMA_VERSION)
        backups = list(self.database.parent.glob('state.backup-*.db'))
        self.assertEqual(backups, [])

    def test_v1_database_is_backed_up_and_migrated_preserving_all_rows(self):
        v1_db = Path(self.temp.name) / 'legacy.db'
        conn = sqlite3.connect(str(v1_db))
        with conn:
            conn.execute('''CREATE TABLE jobs (
                path TEXT PRIMARY KEY, signature TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending', media_key TEXT,
                attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt REAL NOT NULL DEFAULT 0, last_error TEXT
            )''')
            conn.execute('CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT)')
            conn.execute(
                'INSERT INTO jobs(path, signature, status, media_key, attempts, next_attempt, last_error)'
                ' VALUES (?, ?, ?, ?, ?, ?, ?)',
                ('/photos/done.jpg', json.dumps([1, 2, 100, 3, 999]), 'done', 'mk-done', 0, 0, None),
            )
            conn.execute(
                'INSERT INTO jobs(path, signature, status, media_key, attempts, next_attempt, last_error)'
                ' VALUES (?, ?, ?, ?, ?, ?, ?)',
                ('/photos/cleanup.jpg', json.dumps([1, 3, 200, 4]), 'pending', 'mk-clean', 1, 0, 'OSError'),
            )
            conn.execute(
                'INSERT INTO jobs(path, signature, status, media_key, attempts, next_attempt, last_error)'
                ' VALUES (?, ?, ?, ?, ?, ?, ?)',
                ('/photos/failed.jpg', json.dumps([1, 4, 300, 5]), 'failed', None, 5, 9999999999, 'Timeout'),
            )
        conn.close()

        upgraded = StateStore(v1_db)
        self.addCleanup(upgraded.close)
        self.assertEqual(upgraded.schema_version(), CURRENT_SCHEMA_VERSION)

        backups = list(v1_db.parent.glob('legacy.backup-v1-to-v2-*.db'))
        self.assertEqual(len(backups), 1)
        backup_conn = sqlite3.connect(str(backups[0]))
        self.addCleanup(backup_conn.close)
        backup_cols = {row[1] for row in backup_conn.execute('PRAGMA table_info(jobs)').fetchall()}
        self.assertNotIn('result_status', backup_cols)
        # Backup captured the original 5-field signature before signature_fields migration ran.
        old_sig = backup_conn.execute(
            "SELECT signature FROM jobs WHERE path='/photos/done.jpg'"
        ).fetchone()[0]
        self.assertEqual(len(json.loads(old_sig)), 5)

        # All rows survived migration and 5-field signatures were trimmed to 4 fields.
        done_row = upgraded.get('/photos/done.jpg')
        self.assertEqual(done_row['status'], 'done')
        self.assertEqual(done_row['media_key'], 'mk-done')
        self.assertEqual(len(json.loads(done_row['signature'])), 4)
        self.assertEqual(upgraded.get('/photos/cleanup.jpg')['media_key'], 'mk-clean')
        self.assertEqual(upgraded.get('/photos/failed.jpg')['status'], 'failed')

        # Reopening an already-migrated database must not create another backup.
        upgraded.close()
        reopened = StateStore(v1_db)
        self.addCleanup(reopened.close)
        self.assertEqual(len(list(v1_db.parent.glob('legacy.backup-v1-to-v2-*.db'))), 1)

    def test_next_jobs_respects_limit_order_and_mark_uploaded_requires_pending(self):
        with self.assertRaises(ValueError):
            self.store.next_jobs(0)
        paths = [Path(self.temp.name) / f'p{i}.jpg' for i in range(4)]
        for idx, file_path in enumerate(paths):
            file_path.write_bytes(f'photo-{idx}'.encode())
            self.store.enqueue(file_path, [1, idx + 10, 10, 100 + idx])
        batch = self.store.next_jobs(2)
        self.assertEqual([row['path'] for row in batch], [str(paths[0]), str(paths[1])])

        # mark_uploaded must refuse to overwrite a job that is no longer pending.
        job0 = batch[0]
        self.store.complete(job0['path'], job0['signature'], duration=1.25, result_status='uploaded')
        completed = self.store.get(job0['path'])
        self.assertEqual(completed['status'], 'done')
        self.assertEqual(completed['result_status'], 'uploaded')
        self.assertAlmostEqual(completed['upload_duration'], 1.25)
        self.assertIsNotNone(completed['completed_at'])
        self.assertFalse(self.store.mark_uploaded(job0, [1, 10, 10, 100], 'stale-key'))
        self.assertIsNone(self.store.get(job0['path'])['media_key'])
