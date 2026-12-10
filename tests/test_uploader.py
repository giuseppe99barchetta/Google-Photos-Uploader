import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

from watchdog.events import FileCreatedEvent, FileMovedEvent

import script_gphoto
from script_gphoto import (
    FileProcessor,
    PhotoHandler,
    discover_files,
    file_signature,
    wait_until_stable_batch,
)
from upload_state import StateStore

# Written out independently of MEDIA_TYPES, so dropping a format from production fails the tests.
IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.heic', '.avif', '.webp', '.gif', '.tif', '.tiff', '.bmp',
                    '.ico', '.dng'}
VIDEO_EXTENSIONS = {'.mp4', '.mov', '.avi', '.mkv', '.m4v', '.3gp', '.3g2', '.asf', '.divx', '.m2t',
                    '.m2ts', '.mmv', '.mod', '.mpg', '.mts', '.tod', '.wmv'}

class UploadSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'photo.jpg'
        self.path.write_bytes(b'original photo')

    def run_single(self, client, delete_after_upload=False):
        store = StateStore(':memory:')
        self.addCleanup(store.close)
        processor = FileProcessor(
            client, store, delete_after_upload=delete_after_upload, stable_seconds=0)
        processor.submit(self.path)
        processor.process_once()
        return store.get(self.path)

    def test_exception_preserves_original(self):
        client = Mock()
        client.upload.side_effect = ConnectionError('offline')
        job = self.run_single(client, delete_after_upload=True)
        self.assertEqual(job['status'], 'pending')
        self.assertEqual(job['last_error'], 'ConnectionError')
        self.assertEqual(self.path.read_bytes(), b'original photo')

    def test_unconfirmed_result_preserves_original(self):
        for result in ({}, None, {'other.jpg': 'key'}, {self.path.as_posix(): ''}):
            with self.subTest(result=result):
                job = self.run_single(Mock(upload=Mock(return_value=result)), delete_after_upload=True)
                self.assertEqual(job['status'], 'pending')
                self.assertEqual(job['last_error'], 'RuntimeError')
                self.assertIsNone(job['media_key'])
                self.assertTrue(self.path.exists())

    def test_success_preserves_original_by_default(self):
        client = Mock(upload=Mock(return_value={self.path.as_posix(): 'media-key'}))
        job = self.run_single(client)
        self.assertEqual(job['status'], 'done')
        self.assertEqual(job['media_key'], 'media-key')
        self.assertTrue(self.path.exists())

    def test_confirmed_success_can_delete_original(self):
        client = Mock(upload=Mock(return_value={self.path.as_posix(): 'media-key'}))
        job = self.run_single(client, delete_after_upload=True)
        self.assertEqual(job['status'], 'done')
        self.assertFalse(self.path.exists())

    def test_file_changed_during_upload_is_retained(self):
        def upload(**kwargs):
            self.path.write_bytes(b'new larger photo still being copied')
            return {self.path.as_posix(): 'media-key'}
        job = self.run_single(Mock(upload=upload), delete_after_upload=True)
        self.assertEqual(job['status'], 'pending')
        self.assertEqual(job['last_error'], 'FileChangedError')
        self.assertIsNone(job['media_key'])
        self.assertEqual(self.path.read_bytes(), b'new larger photo still being copied')

    def test_unstable_file_times_out_without_upload(self):
        candidates = [({'path': str(self.path)}, self.path, file_signature(self.path))]
        ready, _, failed = wait_until_stable_batch(candidates, stable_seconds=10, stability_timeout=0.01)
        self.assertEqual(ready, [])
        self.assertEqual(len(failed), 1)
        self.assertIsInstance(failed[0][1], TimeoutError)
        self.assertTrue(self.path.exists())

    def test_empty_file_is_not_ready(self):
        self.path.write_bytes(b'')
        candidates = [({'path': str(self.path)}, self.path, file_signature(self.path))]
        ready, _, failed = wait_until_stable_batch(candidates, stable_seconds=0, stability_timeout=0.01)
        self.assertEqual(ready, [])
        self.assertEqual(len(failed), 1)
        self.assertIsInstance(failed[0][1], TimeoutError)

    def test_stability_wait_can_be_cancelled(self):
        stop = Event()
        stop.set()
        candidates = [({'path': str(self.path)}, self.path, file_signature(self.path))]
        with self.assertRaises(InterruptedError):
            wait_until_stable_batch(candidates, stop_event=stop)

    def test_each_copy_change_restarts_the_stability_window(self):
        clock = [0.0]
        stop = Mock()
        stop.is_set.return_value = False

        def advance(seconds):
            clock[0] += seconds
            if clock[0] <= 2:
                self.path.write_bytes(self.path.read_bytes() + b'next chunk')

        stop.wait.side_effect = advance
        candidates = [({'path': str(self.path)}, self.path, file_signature(self.path))]
        with patch('script_gphoto.time.monotonic', side_effect=lambda: clock[0]):
            ready, _, failed = wait_until_stable_batch(
                candidates, stable_seconds=2, stability_timeout=10, stop_event=stop)
        self.assertEqual(len(ready), 1)
        self.assertEqual(failed, [])
        self.assertEqual(clock[0], 4)
        self.assertEqual(stop.wait.call_count, 4)

    def test_initial_scan_finds_existing_media_recursively(self):
        nested = self.path.parent / 'nested'
        nested.mkdir()
        video = nested / 'VIDEO.MP4'
        video.write_bytes(b'video')
        others = {nested / f'clip{index}{extension.upper()}' for index, extension in enumerate(IMAGE_EXTENSIONS | VIDEO_EXTENSIONS)}
        for path in others:
            path.write_bytes(b'media')
        (nested / 'copy.tmp').write_bytes(b'in progress')
        self.assertEqual(set(discover_files(self.path.parent)), {self.path, video, *others})

    def test_hidden_and_system_files_are_skipped(self):
        root = self.path.parent
        hidden = [root / '._photo.jpg', root / '@eaDir' / 'photo.jpg' / 'thumb.jpg',
                  root / '#recycle' / 'old.jpg', root / '.hidden' / 'a.jpg']
        for path in hidden:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'junk')
        self.assertEqual(set(discover_files(root)), {self.path})
        submit = Mock()
        handler = PhotoHandler(submit, root)
        for path in hidden:
            handler.dispatch(FileCreatedEvent(str(path)))
        submit.assert_not_called()

    def test_symlinked_hidden_folder_is_not_submitted(self):
        root = self.path.parent
        visible = root / 'visible'
        visible.mkdir()
        (visible / 'photo.jpg').write_bytes(b'photo')
        (root / '.hidden').mkdir()
        try:
            (root / '.hidden' / 'link').symlink_to(visible, target_is_directory=True)
        except OSError:
            self.skipTest('Symbolic links are not available')
        submit = Mock()
        PhotoHandler(submit, root).dispatch(FileCreatedEvent(str(root / '.hidden' / 'link' / 'photo.jpg')))
        submit.assert_not_called()

    @unittest.skipIf(os.name != 'posix' or os.geteuid() == 0, 'Needs POSIX permissions as non-root')
    def test_unreadable_subfolder_does_not_stop_the_scan(self):
        root = self.path.parent
        locked = root / 'locked'
        locked.mkdir()
        (locked / 'secret.jpg').write_bytes(b'photo')
        later = root / 'zz-later'
        later.mkdir()
        (later / 'later.jpg').write_bytes(b'photo')
        listable = root / 'listable'
        listable.mkdir()
        (listable / 'hidden-metadata.jpg').write_bytes(b'photo')
        locked.chmod(0)
        listable.chmod(0o400)  # names can be listed, metadata cannot be read
        self.addCleanup(locked.chmod, 0o700)
        self.addCleanup(listable.chmod, 0o700)
        self.assertEqual(set(discover_files(root)), {self.path, later / 'later.jpg'})
        with self.assertRaises(FileNotFoundError):
            list(discover_files(root / 'missing'))

    def test_already_quiet_file_skips_the_stability_wait(self):
        clock = [100.0]
        store = StateStore(':memory:')
        self.addCleanup(store.close)
        client = Mock(upload=Mock(return_value={self.path.as_posix(): 'key'}))
        stop = Mock()
        stop.is_set.return_value = False
        stop.wait.side_effect = lambda seconds: clock.__setitem__(0, clock[0] + seconds)
        processor = FileProcessor(client, store, stop_event=stop, stable_seconds=5)
        with patch('script_gphoto.time.monotonic', side_effect=lambda: clock[0]):
            processor.submit(self.path)
            clock[0] += 6
            processor.process_once()
            stop.wait.assert_not_called()
            self.assertEqual(store.get(self.path)['status'], 'done')
            self.assertEqual(processor.first_seen, {})
            # A file changed after submission is requeued and still waits the full window.
            self.path.write_bytes(b'changed photo, longer')
            processor.submit(self.path)
            self.path.write_bytes(b'changed again, much longer photo')
            clock[0] += 6
            self.assertTrue(processor.process_once())
            self.assertEqual(store.get(self.path)['status'], 'pending')
            self.assertTrue(processor.process_once())
            self.assertEqual(store.get(self.path)['status'], 'done')
        self.assertGreaterEqual(sum(call.args[0] for call in stop.wait.call_args_list), 5)

    def test_rename_to_supported_extension_is_submitted(self):
        submit = Mock()
        handler = PhotoHandler(submit, self.path.parent)
        handler.dispatch(FileMovedEvent(str(self.path.with_suffix('.tmp')), str(self.path)))
        submit.assert_called_once_with(self.path)

    def test_outside_folder_is_not_submitted(self):
        submit = Mock()
        PhotoHandler(submit, self.path.parent).dispatch(FileCreatedEvent('/outside/photo.jpg'))
        submit.assert_not_called()

    def test_reconciliation_skips_completed_unchanged_files(self):
        client = Mock(upload=Mock(return_value={self.path.as_posix(): 'key'}))
        store = StateStore(':memory:')
        self.addCleanup(store.close)
        processor = FileProcessor(client, store, stable_seconds=0)
        processor.submit(self.path)
        processor.process_once()
        processor.submit(self.path)
        processor.process_once()
        self.assertEqual(client.upload.call_count, 1)
        self.path.write_bytes(b'changed photo')
        processor.submit(self.path)
        processor.process_once()
        self.assertEqual(client.upload.call_count, 2)



# Runs in a fresh interpreter: a clean built-in MIME table (no registry, no /etc/mime.types) proves the
# startup registration alone makes GPMC accept every format, and GPMC's SIGINT change stays contained.
GPMC_FILTER_CHECK = """
import mimetypes, sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, sys.argv[1])
mimetypes.inited = True
db = mimetypes.MimeTypes()
db.add_type('audio/3gpp', '.3gp')
db.types_map[True].pop('.mkv', None)
mimetypes._db = db
assert mimetypes.guess_type('x.3gp')[0] == 'audio/3gpp' and mimetypes.guess_type('x.mkv')[0] is None
import script_gphoto
from gpmc.client import Client
images, videos = set(sys.argv[3].split()), set(sys.argv[4].split())
assert set(script_gphoto.MEDIA_TYPES) == images | videos, set(script_gphoto.MEDIA_TYPES) ^ (images | videos)
client = SimpleNamespace(valid_mimetypes=['image/', 'video/'])
for extension in images | videos:
    for suffix in (extension, extension.upper()):
        path = Path(sys.argv[2]) / f'file{suffix}'
        path.write_bytes(b'media')
        assert Client._search_for_media_files(client, path, recursive=False) == [path], suffix
        expected = 'video/' if extension in videos else 'image/'
        assert mimetypes.guess_type(path)[0].startswith(expected), suffix
"""


class MediaTypeTests(unittest.TestCase):
    def test_gpmc_accepts_every_supported_format_without_system_mime_types(self):
        app_dir = Path(script_gphoto.__file__).resolve().parent
        with tempfile.TemporaryDirectory() as temp:
            result = subprocess.run([sys.executable, '-I', '-c', GPMC_FILTER_CHECK, str(app_dir), temp,
                                     ' '.join(IMAGE_EXTENSIONS), ' '.join(VIDEO_EXTENSIONS)],
                                    capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
