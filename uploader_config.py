"""Validate configuration before initializing the client or background threads."""

import hashlib
import json
import math
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs

MIN_UPLOAD_THREADS = 1
MAX_UPLOAD_THREADS = 8
MIN_UPLOAD_BATCH_SIZE = 1
MAX_UPLOAD_BATCH_SIZE = 16


def number(env, name, default, integer=False):
    try:
        raw = env.get(name, default)
        if isinstance(raw, bool):
            raise ValueError
        value = int(raw) if integer else float(raw)
        if not math.isfinite(value) or value <= 0:
            raise ValueError
        return value
    except (ValueError, TypeError):
        raise ValueError(f'{name} must be a positive {"integer" if integer else "number"}') from None


def parse_bool(env, name, default=False):
    raw = env.get(name, 'true' if default else 'false')
    if not isinstance(raw, str):
        raise ValueError(f'{name} must be true or false')
    cleaned = raw.lower().strip()
    if cleaned not in ('true', 'false'):
        raise ValueError(f'{name} must be true or false')
    return cleaned == 'true'


def parse_watched_roots(env):
    raw_multi = env.get('WATCHED_FOLDERS', '')
    if not isinstance(raw_multi, str):
        raise ValueError('WATCHED_FOLDERS must be a string')
    if raw_multi.strip():
        entries = [item.strip() for item in raw_multi.split(',')]
        if any(not item for item in entries):
            raise ValueError('WATCHED_FOLDERS must not contain empty entries')
        source = 'WATCHED_FOLDERS'
    else:
        raw_single = env.get('WATCHED_FOLDER', '/data')
        if not isinstance(raw_single, str) or not raw_single.strip():
            raise ValueError('WATCHED_FOLDER cannot be empty')
        entries = [raw_single.strip()]
        source = 'WATCHED_FOLDER'

    roots = []
    for entry in entries:
        if '\x00' in entry:
            raise ValueError(f'{source} cannot contain null bytes')
        candidate = Path(entry)
        if source == 'WATCHED_FOLDERS':
            if '..' in candidate.parts:
                raise ValueError('WATCHED_FOLDERS cannot contain parent traversal segments (..)')
            if candidate.is_symlink():
                raise ValueError('WATCHED_FOLDERS cannot contain symbolic links')
        resolved = candidate.resolve()
        if any(resolved == prev or resolved.is_relative_to(prev) or prev.is_relative_to(resolved)
               for prev in roots):
            raise ValueError('WATCHED_FOLDERS must not contain duplicate or overlapping directories')
        roots.append(resolved)
    return tuple(roots)


def parse_exclude_dirs(env):
    raw = env.get('EXCLUDE_DIRS', '')
    if not isinstance(raw, str):
        raise ValueError('EXCLUDE_DIRS must be a string')
    if not raw.strip():
        return ()
    result = []
    seen = set()
    for part in raw.split(','):
        item = part.strip()
        if not item:
            raise ValueError('EXCLUDE_DIRS must not contain empty entries')
        if '\x00' in item:
            raise ValueError('EXCLUDE_DIRS cannot contain null bytes')
        normalized = item.replace('\\', '/').strip('/')
        if not normalized:
            raise ValueError('EXCLUDE_DIRS contains an invalid path')
        segments = normalized.split('/')
        if any(seg in ('', '.', '..') for seg in segments):
            raise ValueError('EXCLUDE_DIRS cannot contain empty, . or .. segments')
        lowered = '/'.join(segments).lower()
        if lowered not in seen:
            seen.add(lowered)
            result.append(lowered)
    return tuple(result)


def parse_exclude_patterns(env):
    raw = env.get('EXCLUDE_PATTERNS', '')
    if not isinstance(raw, str):
        raise ValueError('EXCLUDE_PATTERNS must be a string')
    if not raw.strip():
        return ()
    result = []
    seen = set()
    for part in raw.split(','):
        item = part.strip()
        if not item:
            raise ValueError('EXCLUDE_PATTERNS must not contain empty entries')
        if '\x00' in item or '/' in item or '\\' in item:
            raise ValueError('EXCLUDE_PATTERNS must match filenames without path separators')
        lowered = item.lower()
        if lowered not in seen:
            seen.add(lowered)
            result.append(lowered)
    return tuple(result)


@dataclass(frozen=True)
class Config:
    root: Path
    state_dir: Path
    auth_data: str = field(repr=False)
    roots: tuple[Path, ...] = ()
    delete_after_upload: bool = False
    recursive: bool = True
    exclude_dirs: tuple[str, ...] = ()
    exclude_patterns: tuple[str, ...] = ()
    stable_seconds: float = 5
    stability_timeout: float = 300
    scan_interval: float = 60
    poll_interval: float = 30
    request_timeout: int = 60
    max_attempts: int = 5
    retry_base: float = 5
    retry_max: float = 3600
    shutdown_timeout: float = 120
    upload_threads: int = 1
    upload_batch_size: int = 1
    log_level: str = 'INFO'

    def __post_init__(self):
        if not self.roots:
            object.__setattr__(self, 'roots', (self.root,))

    @property
    def state_scope(self):
        # Refreshing a token preserves state; switching account, watched folders or
        # deletion mode requires new remote confirmation before considering any source complete.
        scope = {'account': parse_qs(self.auth_data)['Email'][0].casefold(),
                 'root': str(self.root), 'delete': self.delete_after_upload, 'version': 1}
        if len(self.roots) > 1:
            scope['roots'] = [str(root) for root in sorted(self.roots)]
            del scope['root']
        return hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        auth = env.get('AUTH_DATA', '').strip() or env.get('GP_AUTH_DATA', '').strip()
        auth_file = env.get('AUTH_DATA_FILE', '').strip()
        if auth and auth_file:
            raise ValueError('Set either AUTH_DATA or AUTH_DATA_FILE, not both')
        if auth_file:
            try:
                auth = Path(auth_file).read_text(encoding='utf-8').strip()
            except (OSError, UnicodeError):
                raise ValueError('AUTH_DATA_FILE cannot be read') from None
        fields = parse_qs(auth)
        required = {'androidId', 'client_sig', 'callerSig', 'device_country', 'Email',
                    'google_play_services_version', 'lang', 'oauth2_foreground',
                    'sdk_version', 'service', 'Token'}
        if not required.issubset(fields):
            raise ValueError('Provide complete AUTH_DATA or AUTH_DATA_FILE from the captured authentication request')
        delete_after_upload = parse_bool(env, 'DELETE_AFTER_UPLOAD', default=False)
        recursive = parse_bool(env, 'WATCH_RECURSIVE', default=True)
        roots = parse_watched_roots(env)
        exclude_dirs = parse_exclude_dirs(env)
        exclude_patterns = parse_exclude_patterns(env)
        state_value = env.get('STATE_DIR', '/state').strip()
        if not state_value:
            raise ValueError('STATE_DIR cannot be empty')
        state_dir = Path(state_value).resolve()
        for root in roots:
            if state_dir.is_relative_to(root) or root.is_relative_to(state_dir):
                raise ValueError('STATE_DIR and watched folders must be separate directories')
            if root.exists():
                if not root.is_dir():
                    raise ValueError(f'Watched folder must be a directory: {root}')
                if not os.access(root, os.R_OK | os.X_OK):
                    raise ValueError(f'Watched folder must be readable and searchable: {root}')
                if delete_after_upload and not os.access(root, os.W_OK):
                    raise ValueError(f'Watched folder must be writable when deletion is enabled: {root}')
        log_level = env.get('LOG_LEVEL', 'INFO').upper()
        if log_level not in ('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'):
            raise ValueError('LOG_LEVEL must be DEBUG, INFO, WARNING, ERROR or CRITICAL')
        config = cls(
            root=roots[0], roots=roots, state_dir=state_dir, auth_data=auth,
            delete_after_upload=delete_after_upload, recursive=recursive,
            exclude_dirs=exclude_dirs, exclude_patterns=exclude_patterns,
            log_level=log_level,
            stable_seconds=number(env, 'STABLE_SECONDS', 5),
            stability_timeout=number(env, 'STABILITY_TIMEOUT', 300),
            scan_interval=number(env, 'SCAN_INTERVAL', 60),
            poll_interval=number(env, 'POLL_INTERVAL', 30),
            request_timeout=number(env, 'REQUEST_TIMEOUT', 60, integer=True),
            max_attempts=number(env, 'MAX_ATTEMPTS', 5, integer=True),
            retry_base=number(env, 'RETRY_BASE', 5),
            retry_max=number(env, 'RETRY_MAX', 3600),
            shutdown_timeout=number(env, 'SHUTDOWN_TIMEOUT', 120),
            upload_threads=number(env, 'UPLOAD_THREADS', 1, integer=True),
            upload_batch_size=number(env, 'UPLOAD_BATCH_SIZE', 1, integer=True),
        )
        if config.stability_timeout < config.stable_seconds:
            raise ValueError('STABILITY_TIMEOUT must be at least STABLE_SECONDS')
        if config.retry_max < config.retry_base:
            raise ValueError('RETRY_MAX must be at least RETRY_BASE')
        if not MIN_UPLOAD_THREADS <= config.upload_threads <= MAX_UPLOAD_THREADS:
            raise ValueError(
                f'UPLOAD_THREADS must be between {MIN_UPLOAD_THREADS} and {MAX_UPLOAD_THREADS}')
        if not MIN_UPLOAD_BATCH_SIZE <= config.upload_batch_size <= MAX_UPLOAD_BATCH_SIZE:
            raise ValueError(
                f'UPLOAD_BATCH_SIZE must be between {MIN_UPLOAD_BATCH_SIZE} and {MAX_UPLOAD_BATCH_SIZE}')
        try:
            state_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryFile(dir=state_dir) as probe:
                probe.write(b'storage check')
                probe.flush()
        except OSError:
            raise ValueError('STATE_DIR must be a writable directory on local storage') from None
        return config
