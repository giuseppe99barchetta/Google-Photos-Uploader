import tempfile
import unittest
from pathlib import Path
from threading import Event, Thread
from unittest.mock import Mock, patch

from test_config import FAKE_AUTH
from watchdog.events import FileCreatedEvent

from script_gphoto import (
    FileProcessor,
    PhotoHandler,
    WatchPool,
    discover_files,
    file_signature,
    healthcheck,
    run_service,
)
from upload_state import StateStore
from uploader_config import Config


class MultiFolderMonitoringTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.folder_a = self.base / 'camera'
        self.folder_b = self.base / 'family'
        self.folder_a.mkdir()
        self.folder_b.mkdir()
        self.state_dir = self.base / 'state'

    def test_discover_files_and_handler_respect_recursive_and_exclusions(self):
        top_ok = self.folder_a / 'top.jpg'
        top_ok.write_bytes(b'ok')
        top_pattern = self.folder_a / 'shot_PREVIEW.JPG'
        top_pattern.write_bytes(b'preview')
        nested_ok = self.folder_a / 'trip' / 'nested.jpg'
        nested_ok.parent.mkdir()
        nested_ok.write_bytes(b'nested')
        excluded_name = self.folder_a / 'trip' / 'Thumbs' / 'thumb.jpg'
        excluded_name.parent.mkdir()
        excluded_name.write_bytes(b'thumb')
        excluded_rel = self.folder_a / 'archive' / 'raw' / 'clip.mp4'
        excluded_rel.parent.mkdir(parents=True)
        excluded_rel.write_bytes(b'raw')
        sibling_ok = self.folder_a / 'archive' / 'edited' / 'final.jpg'
        sibling_ok.parent.mkdir(parents=True)
        sibling_ok.write_bytes(b'final')

        # Recursive with exclude_dirs + exclude_patterns
        found = set(discover_files(
            self.folder_a,
            recursive=True,
            exclude_dirs=('thumbs', 'archive/raw'),
            exclude_patterns=('*_preview.jpg',),
        ))
        self.assertEqual(found, {top_ok, nested_ok, sibling_ok})

        # Non-recursive skips all subdirectories
        non_rec = set(discover_files(
            self.folder_a,
            recursive=False,
            exclude_patterns=('*_preview.jpg',),
        ))
        self.assertEqual(non_rec, {top_ok})

        # PhotoHandler enforces the same rules on filesystem events
        submitted = []
        handler = PhotoHandler(
            submitted.append,
            self.folder_a,
            recursive=True,
            exclude_dirs=('thumbs', 'archive/raw'),
            exclude_patterns=('*_preview.jpg',),
        )
        for path in (top_ok, top_pattern, nested_ok, excluded_name, excluded_rel, sibling_ok):
            handler.dispatch(FileCreatedEvent(str(path)))
        self.assertEqual(set(submitted), {top_ok, nested_ok, sibling_ok})

        submitted_non_rec = []
        non_rec_handler = PhotoHandler(submitted_non_rec.append, self.folder_a, recursive=False)
        for path in (top_ok, nested_ok):
            non_rec_handler.dispatch(FileCreatedEvent(str(path)))
        self.assertEqual(submitted_non_rec, [top_ok])

    def test_symlinked_excluded_folder_is_not_submitted(self):
        visible = self.folder_a / 'visible'
        visible.mkdir()
        (visible / 'photo.jpg').write_bytes(b'photo')
        thumbs = self.folder_a / 'thumbs'
        thumbs.mkdir()
        try:
            (thumbs / 'link').symlink_to(visible, target_is_directory=True)
        except OSError:
            self.skipTest('Symbolic links are not available')
        submit = Mock()
        handler = PhotoHandler(submit, self.folder_a, exclude_dirs=('thumbs',))
        handler.dispatch(FileCreatedEvent(str(thumbs / 'link' / 'photo.jpg')))
        submit.assert_not_called()

    def test_processor_enforces_multi_root_boundaries_and_exclusion_rules(self):
        store = StateStore(self.base / 'state.db')
        self.addCleanup(store.close)
        photo_a = self.folder_a / 'a.jpg'
        photo_b = self.folder_b / 'b.jpg'
        excluded_thumb = self.folder_a / 'thumbs' / 't.jpg'
        excluded_thumb.parent.mkdir()
        outside = self.base / 'outside' / 'secret.jpg'
        outside.parent.mkdir()
        for path in (photo_a, photo_b, excluded_thumb, outside):
            path.write_bytes(b'data')

        client = Mock(upload=Mock(side_effect=lambda target, **kw: {
            p.as_posix(): f'key-{p.name}' for p in target
        }))
        processor = FileProcessor(
            client, store, delete_after_upload=True, stable_seconds=0,
            roots=(self.folder_a, self.folder_b), exclude_dirs=('thumbs',),
            upload_batch_size=4,
        )
        processor.submit(photo_a)
        processor.submit(photo_b)
        # Simulate pre-existing queued rows for an excluded file and an out-of-root cleanup job.
        store.enqueue(excluded_thumb, file_signature(excluded_thumb))
        store.enqueue(outside, file_signature(outside))
        store.mark_uploaded(store.get(outside), file_signature(outside), 'stale-key')

        processor.process_once()

        # Both in-root valid files uploaded and cleaned up.
        self.assertFalse(photo_a.exists())
        self.assertFalse(photo_b.exists())
        self.assertEqual(store.get(photo_a)['status'], 'done')
        self.assertEqual(store.get(photo_b)['status'], 'done')
        # Filtered un-uploaded file is removed from pending queue (not marked done) so relaxing rules works.
        self.assertTrue(excluded_thumb.exists())
        self.assertIsNone(store.get(excluded_thumb))
        # Outside file refused cleanup and preserved on disk.
        self.assertTrue(outside.exists())
        self.assertEqual(store.get(outside)['status'], 'pending')
        self.assertEqual(store.get(outside)['last_error'], 'ValueError')
        uploaded_paths = set(client.upload.call_args.kwargs['target'].keys())
        self.assertEqual(uploaded_paths, {photo_a, photo_b})

        # Relaxing EXCLUDE_DIRS later allows the previously skipped file to be enqueued and uploaded.
        relaxed = FileProcessor(
            client, store, delete_after_upload=False, stable_seconds=0,
            roots=(self.folder_a, self.folder_b), upload_batch_size=4,
        )
        relaxed.submit(excluded_thumb)
        relaxed.process_once()
        self.assertEqual(store.get(excluded_thumb)['status'], 'done')
        self.assertEqual(store.get(excluded_thumb)['media_key'], 'key-t.jpg')

    def test_watch_pool_handles_partial_unavailability_and_reconnect_rescan(self):
        offline = self.base / 'nas_offline'
        photo_a = self.folder_a / 'a.jpg'
        photo_a.write_bytes(b'a')
        submitted = []
        stop = Event()

        pool = WatchPool((self.folder_a, offline), submitted.append, poll_interval=0.05)
        self.addCleanup(pool.stop)

        # Offline folder makes aggregate health False, but healthy folder still scans.
        self.assertFalse(pool.check())
        self.assertTrue(pool.healthy_by_root[self.folder_a])
        self.assertFalse(pool.healthy_by_root[offline])
        self.assertFalse(pool.reconcile_due(submitted.append, stop, scan_interval=3600))
        self.assertEqual(submitted, [photo_a])

        # Re-running reconcile_due before scan_interval does not re-scan folder_a.
        submitted.clear()
        self.assertFalse(pool.reconcile_due(submitted.append, stop, scan_interval=3600))
        self.assertEqual(submitted, [])

        # When offline folder comes back, only it is rescanned and pool becomes healthy.
        offline.mkdir()
        photo_b = offline / 'b.jpg'
        photo_b.write_bytes(b'b')
        self.assertTrue(pool.check())
        self.assertTrue(pool.reconcile_due(submitted.append, stop, scan_interval=3600))
        self.assertEqual(submitted, [photo_b])

    def test_watch_pool_reconcile_error_in_one_folder_does_not_block_sibling(self):
        photo_b = self.folder_b / 'b.jpg'
        photo_b.write_bytes(b'b')
        submitted = []
        stop = Event()

        pool = WatchPool((self.folder_a, self.folder_b), submitted.append, poll_interval=0.05)
        self.addCleanup(pool.stop)
        self.assertTrue(pool.check())

        real_discover = discover_files

        def flaky_discover(root, **kwargs):
            if Path(root) == self.folder_a:
                raise PermissionError('transient nas disconnect')
            return real_discover(root, **kwargs)

        with patch('script_gphoto.discover_files', side_effect=flaky_discover):
            all_ok = pool.reconcile_due(submitted.append, stop, scan_interval=3600)

        self.assertFalse(all_ok)
        self.assertFalse(pool.healthy_by_root[self.folder_a])
        self.assertEqual(pool.next_scans[self.folder_a], 0)
        self.assertTrue(pool.healthy_by_root[self.folder_b])
        self.assertEqual(submitted, [photo_b])

    def test_run_service_monitors_multiple_folders_with_filters_end_to_end(self):
        existing_a = self.folder_a / 'existing_a.jpg'
        existing_a.write_bytes(b'from-a')
        existing_b = self.folder_b / 'existing_b.png'
        existing_b.write_bytes(b'from-b')
        skipped_dir = self.folder_a / 'thumbs' / 'skip.jpg'
        skipped_dir.parent.mkdir()
        skipped_dir.write_bytes(b'skip-dir')
        skipped_pat = self.folder_b / 'shot_preview.jpg'
        skipped_pat.write_bytes(b'skip-pat')

        env = {
            'AUTH_DATA': FAKE_AUTH,
            'WATCHED_FOLDERS': f'{self.folder_a},{self.folder_b}',
            'EXCLUDE_DIRS': 'thumbs',
            'EXCLUDE_PATTERNS': '*_preview.jpg',
            'STATE_DIR': str(self.state_dir),
            'STABLE_SECONDS': '0.01',
            'POLL_INTERVAL': '0.05',
            'SCAN_INTERVAL': '60',
            'SHUTDOWN_TIMEOUT': '2',
        }
        config = Config.from_env(env)
        stop = Event()
        initial_done = Event()
        live_done = Event()
        uploaded = []
        live_b = self.folder_b / 'live_event.mp4'

        def upload(target, **kwargs):
            paths = list(target.keys()) if isinstance(target, dict) else [Path(target)]
            uploaded.extend(paths)
            if {existing_a, existing_b}.issubset(uploaded):
                initial_done.set()
            if live_b in uploaded:
                live_done.set()
            return {Path(p).as_posix(): f'key-{Path(p).name}' for p in paths}

        client = Mock(upload=Mock(side_effect=upload))

        def drive_and_stop():
            if initial_done.wait(timeout=10):
                tmp = self.folder_b / 'incoming.tmp'
                tmp.write_bytes(b'new-video')
                tmp.rename(live_b)
                live_done.wait(timeout=10)
            # Allow FileProcessor to mark the final batch done before stopping.
            Event().wait(0.05)
            stop.set()

        driver = Thread(target=drive_and_stop, daemon=True)
        driver.start()
        try:
            run_service(config, Mock(return_value=client), stop)
        finally:
            driver.join(timeout=5)

        self.assertFalse(healthcheck(self.state_dir))
        self.assertEqual(set(uploaded), {existing_a, existing_b, live_b})
        store = StateStore(self.state_dir / 'uploads.db')
        self.addCleanup(store.close)
        self.assertEqual(store.get(existing_a)['status'], 'done')
        self.assertEqual(store.get(existing_b)['status'], 'done')
        self.assertEqual(store.get(live_b)['status'], 'done')
        self.assertIsNone(store.get(skipped_dir))
        self.assertIsNone(store.get(skipped_pat))


if __name__ == '__main__':
    unittest.main()
