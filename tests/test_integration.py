import signal
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event, Thread
from unittest.mock import Mock, patch

from test_config import FAKE_AUTH

from script_gphoto import FileProcessor, WatchSupervisor, discover_files
from upload_state import StateStore


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def wait_for(self, predicate):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if predicate():
                return
            Event().wait(0.02)
        self.fail('Timed out waiting for the polling observer and worker')

    def test_initial_scan_and_atomic_rename_reach_real_worker(self):
        photos = self.root / 'photos'
        photos.mkdir()
        existing = photos / 'existing.jpg'
        existing.write_bytes(b'preexisting photo')
        store = StateStore(self.root / 'state.db')
        self.addCleanup(store.close)
        client = Mock()
        client.upload.side_effect = lambda target, **kwargs: (
            {Path(p).as_posix(): 'key' for p in target}
            if isinstance(target, dict)
            else {Path(target).as_posix(): 'key'}
        )
        processor = FileProcessor(client, store, stable_seconds=0)
        worker = Thread(target=processor.run, daemon=True)
        supervisor = WatchSupervisor(photos, processor.submit, poll_interval=0.05)
        try:
            worker.start()
            self.assertTrue(supervisor.check())
            for path in discover_files(photos):
                processor.submit(path)
            self.wait_for(lambda: store.get(existing)['status'] == 'done')
            temporary = photos / 'copy.tmp'
            temporary.write_bytes(b'completed video')
            video = photos / 'video.mp4'
            temporary.rename(video)
            self.wait_for(lambda: store.get(video) and store.get(video)['status'] == 'done')
            self.assertTrue(existing.exists())
            self.assertTrue(video.exists())
            self.assertEqual(client.upload.call_count, 2)
        finally:
            processor.stop_event.set()
            supervisor.stop()
            worker.join(timeout=5)
        self.assertFalse(worker.is_alive())

    def test_real_gpmc_failure_result_preserves_original(self):
        # Importing GPMC changes SIGINT; restore the test runner's handler.
        previous = signal.getsignal(signal.SIGINT)
        try:
            from gpmc import Client
        finally:
            signal.signal(signal.SIGINT, previous)
        photo = self.root / 'photo.jpg'
        photo.write_bytes(b'photo')
        store = StateStore(self.root / 'state.db')
        self.addCleanup(store.close)
        client = Client(auth_data=FAKE_AUTH, log_level='CRITICAL')
        processor = FileProcessor(client, store, delete_after_upload=True, stable_seconds=0)
        processor.submit(photo)
        with patch.object(client, '_upload_file', side_effect=ConnectionError('offline')):
            processor.process_once()
        self.assertTrue(photo.exists())
        job = store.get(photo)
        self.assertEqual(job['status'], 'pending')
        self.assertEqual(job['attempts'], 1)
        self.assertEqual(job['last_error'], 'RuntimeError')
        self.assertIsNone(job['media_key'])

    def test_real_gpmc_concurrent_batch_partial_failure_records_each_file_independently(self):
        previous = signal.getsignal(signal.SIGINT)
        try:
            from gpmc import Client
        finally:
            signal.signal(signal.SIGINT, previous)
        photos = [self.root / f'img_{i}.jpg' for i in range(3)]
        for idx, file_path in enumerate(photos):
            file_path.write_bytes(f'image-data-{idx}'.encode())

        store = StateStore(self.root / 'batch.db')
        self.addCleanup(store.close)
        client = Client(auth_data=FAKE_AUTH, log_level='CRITICAL')

        def fake_upload_file(path, *args, **kwargs):
            callback = kwargs.get('progress_callback')
            if path.name == 'img_1.jpg':
                raise ConnectionError('simulated network failure')
            if callback:
                callback({
                    'phase': 'uploading',
                    'path': path.as_posix(),
                    'filename': path.name,
                    'bytes_completed': path.stat().st_size,
                    'bytes_total': path.stat().st_size,
                })
                callback({
                    'phase': 'complete',
                    'path': path.as_posix(),
                    'filename': path.name,
                    'bytes_completed': path.stat().st_size,
                    'bytes_total': path.stat().st_size,
                })
            return {path.absolute().as_posix(): f'key-{path.name}'}

        processor = FileProcessor(
            client, store, delete_after_upload=True, stable_seconds=0,
            retry_base=60, retry_max=60, upload_threads=2, upload_batch_size=3,
        )
        for file_path in photos:
            processor.submit(file_path)

        with patch.object(client, '_upload_file', side_effect=fake_upload_file):
            self.assertTrue(processor.process_once())

        self.assertFalse(photos[0].exists())
        self.assertTrue(photos[1].exists())
        self.assertFalse(photos[2].exists())
        self.assertEqual(store.get(photos[0])['status'], 'done')
        self.assertEqual(store.get(photos[0])['media_key'], 'key-img_0.jpg')
        self.assertEqual(store.get(photos[1])['status'], 'pending')
        self.assertEqual(store.get(photos[1])['attempts'], 1)
        self.assertIsNone(store.get(photos[1])['media_key'])
        self.assertEqual(store.get(photos[2])['status'], 'done')
        self.assertEqual(store.get(photos[2])['media_key'], 'key-img_2.jpg')
