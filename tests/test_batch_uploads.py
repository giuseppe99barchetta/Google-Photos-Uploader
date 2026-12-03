import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import Mock, patch

from script_gphoto import (
    BatchProgressTracker,
    FileProcessor,
    file_signature,
    wait_until_stable_batch,
)
from upload_state import StateStore


class BatchUploadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.store = StateStore(self.root / 'state.db')
        self.addCleanup(self.store.close)

    def make_photo(self, name, data=b'photo-bytes'):
        path = self.root / name
        path.write_bytes(data)
        return path

    def test_invalid_processor_concurrency_arguments_are_rejected(self):
        client = Mock()
        with self.assertRaises(ValueError):
            FileProcessor(client, self.store, upload_threads=0)
        with self.assertRaises(ValueError):
            FileProcessor(client, self.store, upload_batch_size=0)

    def test_batch_collects_up_to_batch_size_and_caps_threads(self):
        photos = [self.make_photo(f'p{i}.jpg', f'content-{i}'.encode()) for i in range(5)]
        calls = []

        def upload(target, **kwargs):
            calls.append((set(target.keys()), kwargs['threads'], kwargs['delete_from_host']))
            return {p.as_posix(): f'key-{p.name}' for p in target}

        client = Mock(upload=Mock(side_effect=upload))
        processor = FileProcessor(
            client, self.store, stable_seconds=0, upload_threads=4, upload_batch_size=3)
        for photo in photos:
            processor.submit(photo)

        self.assertTrue(processor.process_once())
        self.assertTrue(processor.process_once())
        self.assertFalse(processor.process_once())

        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], ({photos[0], photos[1], photos[2]}, 3, False))
        self.assertEqual(calls[1], ({photos[3], photos[4]}, 2, False))
        for photo in photos:
            row = self.store.get(photo)
            self.assertEqual(row['status'], 'done')
            self.assertEqual(row['result_status'], 'uploaded')
            self.assertTrue(photo.exists())

    def test_progress_callback_complete_cannot_confirm_without_return_dict(self):
        photo = self.make_photo('unconfirmed.jpg')

        def upload(target, progress_callback=None, **kwargs):
            if progress_callback:
                progress_callback({
                    'phase': 'uploading', 'path': photo.as_posix(),
                    'bytes_completed': 11, 'bytes_total': 11,
                })
                progress_callback({
                    'phase': 'complete', 'path': photo.as_posix(),
                    'bytes_completed': 11, 'bytes_total': 11,
                })
            return {}

        client = Mock(upload=Mock(side_effect=upload))
        processor = FileProcessor(
            client, self.store, delete_after_upload=True, stable_seconds=0, retry_base=60, retry_max=60)
        processor.submit(photo)
        processor.process_once()

        self.assertTrue(photo.exists())
        row = self.store.get(photo)
        self.assertEqual(row['status'], 'pending')
        self.assertEqual(row['attempts'], 1)
        self.assertIsNone(row['media_key'])

    def test_partial_batch_failure_preserves_unconfirmed_and_confirms_succeeded(self):
        p1 = self.make_photo('ok.jpg', b'first')
        p2 = self.make_photo('missing_key.jpg', b'second')
        p3 = self.make_photo('blank_key.jpg', b'third')
        p4 = self.make_photo('dup.jpg', b'fourth')

        def upload(target, progress_callback=None, **kwargs):
            if progress_callback:
                progress_callback({'phase': 'skipped', 'path': p4.as_posix()})
                progress_callback({'phase': 'error', 'path': p2.as_posix()})
            return {
                p1.as_posix(): 'key-1',
                p3.as_posix(): '   ',
                p4.as_posix(): 'key-dup',
            }

        client = Mock(upload=Mock(side_effect=upload))
        processor = FileProcessor(
            client, self.store, delete_after_upload=True, stable_seconds=0,
            retry_base=60, retry_max=60, upload_batch_size=4)
        for photo in (p1, p2, p3, p4):
            processor.submit(photo)
        processor.process_once()

        self.assertFalse(p1.exists())
        self.assertTrue(p2.exists())
        self.assertTrue(p3.exists())
        self.assertFalse(p4.exists())
        self.assertEqual(self.store.get(p1)['status'], 'done')
        self.assertEqual(self.store.get(p1)['result_status'], 'uploaded')
        self.assertEqual(self.store.get(p2)['status'], 'pending')
        self.assertEqual(self.store.get(p2)['attempts'], 1)
        self.assertEqual(self.store.get(p3)['status'], 'pending')
        self.assertEqual(self.store.get(p3)['attempts'], 1)
        self.assertEqual(self.store.get(p4)['status'], 'done')
        self.assertEqual(self.store.get(p4)['result_status'], 'skipped')

    def test_batch_exception_retries_all_files_and_preserves_originals(self):
        photos = [self.make_photo(f'fail_{i}.jpg') for i in range(3)]
        client = Mock(upload=Mock(side_effect=ConnectionError('network down')))
        processor = FileProcessor(
            client, self.store, delete_after_upload=True, stable_seconds=0,
            retry_base=30, retry_max=300, upload_batch_size=4)
        for photo in photos:
            processor.submit(photo)
        processor.process_once()

        for photo in photos:
            self.assertTrue(photo.exists())
            row = self.store.get(photo)
            self.assertEqual(row['status'], 'pending')
            self.assertEqual(row['attempts'], 1)
            self.assertEqual(row['last_error'], 'ConnectionError')

    def test_file_changed_during_batch_upload_is_retained_while_sibling_completes(self):
        stable = self.make_photo('stable.jpg', b'stable-photo')
        mutating = self.make_photo('mutating.jpg', b'before-upload')

        def upload(target, **kwargs):
            mutating.write_bytes(b'modified-while-uploading')
            return {p.as_posix(): f'key-{p.name}' for p in target}

        client = Mock(upload=Mock(side_effect=upload))
        processor = FileProcessor(
            client, self.store, delete_after_upload=True, stable_seconds=0,
            retry_base=60, retry_max=60, upload_batch_size=4)
        processor.submit(stable)
        processor.submit(mutating)
        processor.process_once()

        self.assertFalse(stable.exists())
        self.assertTrue(mutating.exists())
        self.assertEqual(mutating.read_bytes(), b'modified-while-uploading')
        self.assertEqual(self.store.get(stable)['status'], 'done')
        self.assertEqual(self.store.get(mutating)['status'], 'pending')
        self.assertIsNone(self.store.get(mutating)['media_key'])
        self.assertEqual(self.store.get(mutating)['last_error'], 'FileChangedError')

    def test_ready_file_is_not_stalled_behind_growing_or_empty_sibling(self):
        clock = [100.0]
        ready_photo = self.make_photo('ready.jpg', b'ready-data')
        empty_photo = self.make_photo('empty.jpg', b'')
        growing_photo = self.make_photo('growing.jpg', b'chunk1')

        client = Mock(upload=Mock(side_effect=lambda target, **kw: {
            p.as_posix(): f'key-{p.name}' for p in target
        }))
        stop = Mock()
        stop.is_set.return_value = False
        stop.wait.side_effect = lambda seconds: clock.__setitem__(0, clock[0] + seconds)
        processor = FileProcessor(
            client, self.store, stop_event=stop, stable_seconds=5, upload_batch_size=4)

        with patch('script_gphoto.time.monotonic', side_effect=lambda: clock[0]):
            processor.submit(ready_photo)
            processor.submit(empty_photo)
            clock[0] += 6
            processor.submit(growing_photo)
            # ready_photo has been quiet for 6s; empty_photo is 0 bytes; growing_photo just arrived.
            self.assertTrue(processor.process_once())

        stop.wait.assert_not_called()
        self.assertEqual(self.store.get(ready_photo)['status'], 'done')
        self.assertEqual(self.store.get(empty_photo)['status'], 'pending')
        self.assertEqual(self.store.get(growing_photo)['status'], 'pending')
        client.upload.assert_called_once()
        uploaded_targets = set(client.upload.call_args.kwargs['target'].keys())
        self.assertEqual(uploaded_targets, {ready_photo})

    def test_wait_until_stable_batch_handles_vanished_changed_and_cancelled(self):
        p_ready = self.make_photo('a.jpg', b'ready')
        p_missing = self.root / 'vanished.jpg'
        p_growing = self.make_photo('c.jpg', b'v1')
        sig_ready = file_signature(p_ready)
        sig_growing = file_signature(p_growing)

        # Modify growing file before check so it gets deferred rather than uploaded with stale sig.
        p_growing.write_bytes(b'v2-bigger')
        candidates = [
            ({'path': str(p_ready)}, p_ready, sig_ready),
            ({'path': str(p_missing)}, p_missing, (1, 1, 5, 1)),
            ({'path': str(p_growing)}, p_growing, sig_growing),
        ]
        clock = [100.0]
        known_map = {str(p_ready): (sig_ready, 90.0)}
        with patch('script_gphoto.time.monotonic', side_effect=lambda: clock[0]):
            ready, changed_deferred, failed = wait_until_stable_batch(
                candidates, stable_seconds=5, stability_timeout=30, known_map=known_map)
        self.assertEqual([path for _, path, _ in ready], [p_ready])
        self.assertEqual([path for _, path, _ in changed_deferred], [p_growing])
        self.assertEqual(len(failed), 1)
        self.assertIsInstance(failed[0][1], FileNotFoundError)

        stop = Event()
        stop.set()
        with self.assertRaises(InterruptedError):
            wait_until_stable_batch(candidates[:1], stable_seconds=5, stop_event=stop)

    def test_batch_progress_tracker_is_thread_safe_and_tracks_concurrency(self):
        tracker = BatchProgressTracker(batch_size=3, progress_interval=60.0)
        barrier = Barrier(2)

        def worker(name):
            tracker.handle_event({
                'phase': 'uploading', 'path': f'/data/{name}',
                'bytes_completed': 25, 'bytes_total': 100,
            })
            barrier.wait(timeout=5)
            tracker.handle_event({
                'phase': 'uploading', 'path': f'/data/{name}',
                'bytes_completed': 100, 'bytes_total': 100,
            })
            tracker.handle_event({'phase': 'complete', 'path': f'/data/{name}'})

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(worker, 'one.jpg')
            f2 = pool.submit(worker, 'two.jpg')
            f1.result()
            f2.result()

        self.assertEqual(tracker.max_active, 2)
        self.assertEqual(tracker.active_count, 0)
        self.assertEqual(tracker.terminal_phase('/data/one.jpg'), 'complete')
        self.assertEqual(tracker.terminal_phase('/data/two.jpg'), 'complete')
        snap = tracker.snapshot()
        self.assertEqual(snap['batch_size'], 3)
        self.assertEqual(snap['max_active'], 2)

    def test_shutdown_during_batch_defers_cleanup_for_confirmed_files(self):
        p1 = self.make_photo('s1.jpg', b'one')
        p2 = self.make_photo('s2.jpg', b'two')
        stop = Event()

        def upload(target, **kwargs):
            stop.set()
            return {p.as_posix(): f'key-{p.name}' for p in target}

        client = Mock(upload=Mock(side_effect=upload))
        processor = FileProcessor(
            client, self.store, delete_after_upload=True, stop_event=stop,
            stable_seconds=0, upload_batch_size=4)
        processor.submit(p1)
        processor.submit(p2)
        processor.process_once()

        # Both confirmations are saved durably, neither original was deleted during shutdown.
        self.assertTrue(p1.exists())
        self.assertTrue(p2.exists())
        self.assertEqual(self.store.get(p1)['media_key'], 'key-s1.jpg')
        self.assertEqual(self.store.get(p1)['status'], 'pending')
        self.assertEqual(self.store.get(p2)['media_key'], 'key-s2.jpg')
        self.assertEqual(self.store.get(p2)['status'], 'pending')

        # After restart, cleanup runs without re-uploading.
        resumed = FileProcessor(client, self.store, delete_after_upload=True, stable_seconds=0)
        resumed.process_once()
        self.assertFalse(p1.exists())
        self.assertFalse(p2.exists())
        self.assertEqual(self.store.get(p1)['status'], 'done')
        self.assertEqual(self.store.get(p2)['status'], 'done')
        client.upload.assert_called_once()


if __name__ == '__main__':
    unittest.main()
