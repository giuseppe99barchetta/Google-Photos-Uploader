import os
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlencode

from uploader_config import Config

FAKE_AUTH = urlencode({
    'androidId': 'test-device', 'client_sig': 'test-signature',
    'callerSig': 'test-signature', 'device_country': 'it',
    'Email': 'test@example.invalid', 'google_play_services_version': '1',
    'lang': 'it', 'oauth2_foreground': '1', 'sdk_version': '28',
    'service': 'oauth2:https://www.googleapis.com/auth/photos.native',
    'Token': 'fake-token-for-offline-tests-only',
})


class ConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.photos = self.base / 'photos'
        self.photos.mkdir()
        self.env = {'AUTH_DATA': FAKE_AUTH, 'WATCHED_FOLDER': str(self.photos),
                    'STATE_DIR': str(self.base / 'state')}

    def test_defaults_preserve_originals_and_hide_credentials_in_repr(self):
        config = Config.from_env(self.env)
        self.assertFalse(config.delete_after_upload)
        self.assertEqual(config.roots, (config.root,))
        self.assertTrue(config.recursive)
        self.assertEqual(config.exclude_dirs, ())
        self.assertEqual(config.exclude_patterns, ())
        self.assertEqual(config.upload_threads, 1)
        self.assertEqual(config.upload_batch_size, 1)
        self.assertNotIn('fake-token', repr(config))
        self.assertTrue(config.state_dir.is_dir())

    def test_upload_concurrency_settings_validate_bounds(self):
        config = Config.from_env({**self.env, 'UPLOAD_THREADS': '1', 'UPLOAD_BATCH_SIZE': '1'})
        self.assertEqual((config.upload_threads, config.upload_batch_size), (1, 1))
        config = Config.from_env({**self.env, 'UPLOAD_THREADS': '8', 'UPLOAD_BATCH_SIZE': '16'})
        self.assertEqual((config.upload_threads, config.upload_batch_size), (8, 16))
        for option, value in [('UPLOAD_THREADS', '0'), ('UPLOAD_THREADS', '9'),
                              ('UPLOAD_THREADS', '1.5'), ('UPLOAD_THREADS', 'abc'),
                              ('UPLOAD_THREADS', True),
                              ('UPLOAD_BATCH_SIZE', '0'), ('UPLOAD_BATCH_SIZE', '17'),
                              ('UPLOAD_BATCH_SIZE', '-2'), ('UPLOAD_BATCH_SIZE', False)]:
            with self.subTest(option=option, value=value):
                with self.assertRaises(ValueError):
                    Config.from_env({**self.env, option: value})

    def test_missing_or_placeholder_authentication_fails_without_echoing_input(self):
        for auth in ('', 'INSERT_YOUR_AUTH_DATA_HERE', 'Token=private-value'):
            with self.subTest(auth=auth):
                with self.assertRaises(ValueError) as error:
                    Config.from_env({**self.env, 'AUTH_DATA': auth})
                self.assertNotIn('private-value', str(error.exception))

    def test_secret_file_is_supported(self):
        secret = self.base / 'auth.txt'
        secret.write_text(FAKE_AUTH + '\n', encoding='utf-8')
        config = Config.from_env({**self.env, 'AUTH_DATA': '', 'AUTH_DATA_FILE': str(secret)})
        self.assertEqual(config.auth_data, FAKE_AUTH)

    def test_conflicting_credentials_are_rejected(self):
        with self.assertRaises(ValueError):
            Config.from_env({**self.env, 'AUTH_DATA_FILE': 'secret.txt'})

    def test_invalid_numbers_and_booleans_are_rejected(self):
        for option, value in [('STABLE_SECONDS', 'nan'), ('SCAN_INTERVAL', 'inf'),
                              ('REQUEST_TIMEOUT', '0'), ('MAX_ATTEMPTS', '1.5'),
                              ('RETRY_BASE', '-1'), ('DELETE_AFTER_UPLOAD', 'yes')]:
            with self.subTest(option=option):
                with self.assertRaises(ValueError):
                    Config.from_env({**self.env, option: value})

    def test_state_must_not_overlap_watched_folder(self):
        for state in (self.photos, self.photos / 'state', self.base):
            with self.subTest(state=state):
                with self.assertRaises(ValueError):
                    Config.from_env({**self.env, 'STATE_DIR': str(state)})

    def test_missing_nas_at_startup_can_be_recovered_by_supervisor(self):
        config = Config.from_env({**self.env, 'WATCHED_FOLDER': str(self.base / 'offline')})
        self.assertFalse(config.root.exists())

    def test_invalid_interval_relationships_are_rejected(self):
        for options in ({'STABILITY_TIMEOUT': '1'}, {'RETRY_MAX': '1'}):
            with self.assertRaises(ValueError):
                Config.from_env({**self.env, **options})

    def test_state_scope_tracks_account_and_deletion_mode_but_not_token_refresh(self):
        original = Config.from_env(self.env).state_scope
        refreshed = Config.from_env({**self.env, 'AUTH_DATA': FAKE_AUTH.replace('fake-token', 'new-token')})
        self.assertEqual(original, refreshed.state_scope)
        other_account = Config.from_env({**self.env, 'AUTH_DATA': FAKE_AUTH.replace('test%40', 'other%40')})
        self.assertNotEqual(original, other_account.state_scope)
        deletion = Config.from_env({**self.env, 'DELETE_AFTER_UPLOAD': 'true'})
        self.assertNotEqual(original, deletion.state_scope)

    def test_watched_folders_parsing_and_scope_behavior(self):
        second = self.base / 'videos'
        second.mkdir()
        # Empty WATCHED_FOLDERS falls back to WATCHED_FOLDER with identical scope.
        single = Config.from_env(self.env)
        fallback = Config.from_env({**self.env, 'WATCHED_FOLDERS': '   '})
        self.assertEqual(fallback.roots, single.roots)
        self.assertEqual(fallback.state_scope, single.state_scope)

        # Multiple folders override WATCHED_FOLDER; scope is order-independent.
        multi_ab = Config.from_env({**self.env, 'WATCHED_FOLDERS': f' {self.photos} , {second} '})
        multi_ba = Config.from_env({**self.env, 'WATCHED_FOLDERS': f'{second},{self.photos}'})
        self.assertEqual(multi_ab.roots, (self.photos.resolve(), second.resolve()))
        self.assertEqual(multi_ab.root, self.photos.resolve())
        self.assertEqual(multi_ab.state_scope, multi_ba.state_scope)
        self.assertNotEqual(multi_ab.state_scope, single.state_scope)

    def test_watched_folders_rejects_overlaps_traversal_symlinks_and_state_overlap(self):
        nested = self.photos / 'nested'
        nested.mkdir()
        second = self.base / 'videos'
        second.mkdir()
        invalid_values = [
            ',',
            f'{self.photos},',
            f'{self.photos},,{second}',
            f'{self.photos},{self.photos}',
            f'{self.photos},{nested}',
            f'{nested},{self.photos}',
            f'{self.photos}/../videos',
            f'{self.photos}\x00',
        ]
        for value in invalid_values:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    Config.from_env({**self.env, 'WATCHED_FOLDERS': value})

        with self.assertRaises(ValueError):
            Config.from_env({
                **self.env,
                'WATCHED_FOLDERS': f'{self.photos},{second}',
                'STATE_DIR': str(second / 'state'),
            })

        link = self.base / 'link_folder'
        try:
            link.symlink_to(second, target_is_directory=True)
        except OSError:
            self.skipTest('Symbolic links are not available')
        with self.assertRaises(ValueError):
            Config.from_env({**self.env, 'WATCHED_FOLDERS': f'{self.photos},{link}'})

        # Legacy WATCHED_FOLDER remains backwards-compatible with resolved .. and symlink paths.
        relative_legacy = Config.from_env({**self.env, 'WATCHED_FOLDER': f'{self.photos}/../videos'})
        self.assertEqual(relative_legacy.root, second.resolve())
        symlink_legacy = Config.from_env({**self.env, 'WATCHED_FOLDER': str(link)})
        self.assertEqual(symlink_legacy.root, second.resolve())

    @unittest.skipIf(os.name != 'posix' or os.geteuid() == 0, 'Needs POSIX permissions as non-root')
    def test_deletion_requires_every_existing_watched_folder_to_be_writable(self):
        readonly = self.base / 'readonly'
        readonly.mkdir()
        readonly.chmod(0o500)
        self.addCleanup(readonly.chmod, 0o700)
        # Read-only is accepted when deletion is disabled.
        config = Config.from_env({**self.env, 'WATCHED_FOLDERS': f'{self.photos},{readonly}'})
        self.assertEqual(len(config.roots), 2)
        with self.assertRaises(ValueError):
            Config.from_env({
                **self.env,
                'WATCHED_FOLDERS': f'{self.photos},{readonly}',
                'DELETE_AFTER_UPLOAD': 'true',
            })

    def test_recursive_and_exclusion_filters_parse_and_validate(self):
        config = Config.from_env({
            **self.env,
            'WATCH_RECURSIVE': 'false',
            'EXCLUDE_DIRS': ' Thumbs , encoded-video , Archive\\Raw/ , thumbs ',
            'EXCLUDE_PATTERNS': ' *_Preview.JPG , thumb_* , *_preview.jpg ',
        })
        self.assertFalse(config.recursive)
        self.assertEqual(config.exclude_dirs, ('thumbs', 'encoded-video', 'archive/raw'))
        self.assertEqual(config.exclude_patterns, ('*_preview.jpg', 'thumb_*'))

        for option, value in [
            ('WATCH_RECURSIVE', 'yes'),
            ('WATCH_RECURSIVE', True),
            ('EXCLUDE_DIRS', ','),
            ('EXCLUDE_DIRS', 'thumbs,,raw'),
            ('EXCLUDE_DIRS', '../outside'),
            ('EXCLUDE_DIRS', 'a/./b'),
            ('EXCLUDE_DIRS', '/'),
            ('EXCLUDE_PATTERNS', ','),
            ('EXCLUDE_PATTERNS', '*.tmp,'),
            ('EXCLUDE_PATTERNS', 'sub/*.jpg'),
            ('EXCLUDE_PATTERNS', 'sub\\*.jpg'),
        ]:
            with self.subTest(option=option, value=value):
                with self.assertRaises(ValueError):
                    Config.from_env({**self.env, option: value})
