"""Candidate persistent storage helper. Never calls Discord; credentials are excluded.
Backups are per-file snapshots, not a cross-database point-in-time transaction.
For cross-database consistency, take the backup with the bot stopped.
"""
from __future__ import annotations
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

KNOWN_DB = frozenset({
    'matches.db', 'team_registration.db', 'auction.db', 'auto_results.db',
    'betting.db',
    'groups_schedule.db', 'moderation.db', 'points_table.db',
    'reserve_matches.db', 'livedraw_settings.db',
})
CONFIG = frozenset({'brand_names.json', 'cogs/results_config.json'})
RETIRED_STORAGE = frozenset({'custom_embeds.db', 'custom_image_commands.db', 'noteam_state.json'})
SUFFIXES = {'.db', '.sqlite', '.sqlite3'}
MANIFEST = 'manifest.json'
MAX_FILE = 512 * 1024 * 1024
MAX_TOTAL = 2 * 1024 * 1024 * 1024


def _allowed(name: str) -> bool:
    p = PurePosixPath(name)
    return (name in CONFIG or name in RETIRED_STORAGE or (p.name == name and not name.startswith('.') and p.suffix in SUFFIXES))


def _path(root: Path, name: str) -> Path:
    if not _allowed(name):
        raise ValueError(f'Unsupported storage path: {name!r}')
    p = root / name
    if p.is_symlink() or any(x.is_symlink() for x in p.parents if x != root and root in x.parents):
        raise ValueError(f'Symlink is not an accepted storage path: {name!r}')
    if not p.resolve().is_relative_to(root.resolve()):
        raise ValueError('Storage path escapes the project')
    return p


def inventory(root: Path) -> list[str]:
    root = root.resolve()
    names = KNOWN_DB | CONFIG | {p.name for p in root.iterdir() if p.suffix in SUFFIXES and p.is_file()}
    return sorted(name for name in names - RETIRED_STORAGE if _path(root, name).is_file())


def _digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for b in iter(lambda: f.read(1024 * 1024), b''):
            h.update(b)
    return h.hexdigest()


def _integrity(path: Path) -> None:
    if path.suffix in SUFFIXES:
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=10)) as db:
            if db.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                raise ValueError(f'Integrity check failed: {path.name}')
    else:
        with path.open(encoding='utf-8') as f:
            if not isinstance(json.load(f), dict):
                raise ValueError(f'Expected JSON mapping: {path.name}')


def create_backup(root: Path, destination: Path) -> list[str]:
    """Create a validated ZIP via temp files; never overwrite an existing archive."""
    root = root.resolve()
    destination = destination.resolve()
    if destination.exists():
        raise FileExistsError(destination)
    if destination.is_relative_to(root) and _allowed(destination.relative_to(root).as_posix()):
        raise ValueError('Backup destination overlaps persistent data')
    destination.parent.mkdir(parents=True, exist_ok=True)
    names = inventory(root)
    if not names:
        raise ValueError('No persistent storage found')
    with tempfile.TemporaryDirectory(prefix='.backup-', dir=destination.parent) as tmpdir:
        tmp = Path(tmpdir)
        archive_path = tmp / 'snapshot.zip'
        entries = []
        with zipfile.ZipFile(archive_path, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=3) as archive:
            for index, name in enumerate(names):
                source = _path(root, name)
                snapshot = tmp / f'{index}{source.suffix}'
                if source.suffix in SUFFIXES:
                    with closing(sqlite3.connect(source.resolve().as_uri()+'?mode=ro', uri=True, timeout=10)) as src, closing(sqlite3.connect(snapshot)) as dst:
                        src.backup(dst)
                else:
                    shutil.copyfile(source, snapshot)
                _integrity(snapshot)
                size = snapshot.stat().st_size
                if not size or size > MAX_FILE:
                    raise ValueError(f'Unsupported snapshot size: {name}')
                entries.append({'path': name, 'size': size, 'sha256': _digest(snapshot)})
                if sum(e['size'] for e in entries) > MAX_TOTAL:
                    raise ValueError('Backup exceeds configured size limit')
                archive.write(snapshot, arcname=name)
            archive.writestr(MANIFEST, json.dumps({'version': 1, 'created_at': datetime.now(timezone.utc).isoformat(),
                                                   'consistency': 'per-file snapshots', 'files': entries}, indent=2))
        with zipfile.ZipFile(archive_path) as archive:
            if archive.testzip() is not None:
                raise ValueError('Backup ZIP verification failed')
        # link is atomic and refuses overwrite (archive lives on same filesystem).
        os.link(archive_path, destination)
    return names


def stage_backup(root: Path, archive_path: Path, staging: Path) -> list[str]:
    """Validate and stream every entry into a fresh staging directory, never production."""
    root = root.resolve()
    staging.mkdir(parents=True, exist_ok=False)
    with zipfile.ZipFile(archive_path) as archive:
        items = archive.infolist()
        names = [i.filename for i in items]
        if len(names) != len(set(names)):
            raise ValueError('Duplicate archive entries')
        data_names = [n for n in names if n != MANIFEST]
        if not data_names or not all(_allowed(n) for n in data_names):
            raise ValueError('Unexpected archive file')
        if sum(i.file_size for i in items) > MAX_TOTAL or any(i.file_size > MAX_FILE for i in items):
            raise ValueError('Archive exceeds size limit')
        manifest = None
        if MANIFEST in names:
            if archive.getinfo(MANIFEST).file_size > 1024 * 1024:
                raise ValueError('Manifest too large')
            manifest = json.loads(archive.read(MANIFEST))
            if manifest.get('version') != 1:
                raise ValueError('Unsupported manifest version')
            files = manifest.get('files', [])
            expected = {x['path']: x for x in files}
            if len(expected) != len(files) or set(expected) != set(data_names):
                raise ValueError('Manifest mismatch')
        else:
            # Legacy utility archives only contained these two DBs.
            if not set(data_names).issubset({'matches.db', 'team_registration.db'}):
                raise ValueError('Unrecognized legacy archive')
        for name in data_names:
            _path(root, name)
            target = staging / name
            target.parent.mkdir(parents=True, exist_ok=True)
            size = 0
            with archive.open(name) as src, target.open('xb') as dst:
                while chunk := src.read(1024 * 1024):
                    size += len(chunk)
                    if size > MAX_FILE:
                        raise ValueError('Entry exceeds size limit')
                    dst.write(chunk)
            if size != archive.getinfo(name).file_size or size == 0:
                raise ValueError('Invalid entry size')
            if manifest and (size != expected[name]['size'] or _digest(target) != expected[name]['sha256']):
                raise ValueError(f'Manifest checksum mismatch: {name}')
            _integrity(target)
    return data_names


def validate_backup(root: Path, archive_path: Path) -> list[str]:
    with tempfile.TemporaryDirectory(prefix='.validate-', dir=archive_path.parent) as temp:
        return stage_backup(root, archive_path, Path(temp)/'staged')

# The live Discord command only validates; actual restoration is offline.

# Offline restore deliberately requires a stopped process. A durable recovery
# directory blocks bot startup until all replacements succeed or are rolled back.
RECOVERY_DIR = '.restore-in-progress'


def _fsync_dir(path: Path) -> None:
    if os.name != 'nt':
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _sync_file(path: Path) -> None:
    with path.open('rb') as f:
        os.fsync(f.fileno())


def _atomic_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=dst.parent, prefix='.restore-file-', delete=False) as f:
            tmp = Path(f.name)
            with src.open('rb') as source:
                shutil.copyfileobj(source, f, 1024 * 1024)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, dst)
        _fsync_dir(dst.parent)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def _require_clean_db_sidecars(root: Path, names: list[str]) -> None:
    for name in names:
        if Path(name).suffix not in SUFFIXES:
            continue
        for suffix in ('-wal', '-shm', '-journal'):
            if (root / (name + suffix)).exists():
                raise RuntimeError(f'SQLite sidecar exists for {name}; stop the bot cleanly before restoring.')


def _write_journal(path: Path, value: dict) -> None:
    with path.open('x', encoding='utf-8') as f:
        json.dump(value, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    _fsync_dir(path.parent)


def rollback_offline(root: Path, *, confirmed_stopped: bool = False) -> None:
    if not confirmed_stopped:
        raise RuntimeError('Explicit confirmation that the bot is stopped is required.')
    root = root.resolve()
    recovery = root / RECOVERY_DIR
    journal = recovery / 'journal.json'
    if not journal.is_file():
        raise RuntimeError('No complete recovery journal; inspect the recovery directory before proceeding.')
    plan = json.loads(journal.read_text(encoding='utf-8'))
    names = list(plan['originals'])
    _require_clean_db_sidecars(root, names)
    # Verify all recovery copies before touching any target.
    for name in names:
        target = _path(root, name)
        original = recovery / 'originals' / name
        expected = plan['originals'][name]
        if expected is not None and (not original.is_file() or _digest(original) != expected):
            raise RuntimeError(f'Recovery copy missing or invalid: {name}')
    for name in names:
        target = _path(root, name)
        if plan['originals'][name] is not None:
            _atomic_copy(recovery / 'originals' / name, target)
        elif target.exists():
            # Preserve a newly created restored file in the recovery directory,
            # rather than deleting data during rollback.
            rejected = recovery / 'rejected' / name
            rejected.parent.mkdir(parents=True, exist_ok=True)
            os.replace(target, rejected)
            _fsync_dir(target.parent)
    # Keep the complete recovery folder for inspection; never delete the originals.
    archived = root / ('restore-rolled-back-' + plan['id'])
    os.replace(recovery, archived)
    _fsync_dir(root)


def restore_offline(root: Path, archive_path: Path, *, confirmed_stopped: bool = False) -> list[str]:
    if not confirmed_stopped:
        raise RuntimeError('Explicit confirmation that the bot is stopped is required.')
    root = root.resolve()
    recovery = root / RECOVERY_DIR
    recovery.mkdir(exist_ok=False)  # existing marker means recovery is required
    journal = recovery / 'journal.json'
    try:
        names = [name for name in stage_backup(root, archive_path, recovery / 'staged')
                 if name not in RETIRED_STORAGE]
        if not names:
            raise ValueError('Backup contains only retired features; nothing to restore.')
        missing = set(inventory(root)) - set(names)
        if missing:
            raise ValueError('Backup omits current persistent files: ' + ', '.join(sorted(missing)))
        _require_clean_db_sidecars(root, names)
        originals = {}
        for name in names:
            src = _path(root, name)
            if src.exists():
                _integrity(src)
                dst = recovery / 'originals' / name
                dst.parent.mkdir(parents=True, exist_ok=True)
                _atomic_copy(src, dst)
                originals[name] = _digest(dst)
            else:
                originals[name] = None
        ident = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')
        _write_journal(journal, {'id': ident, 'originals': originals, 'archive': archive_path.name})
        _fsync_dir(root)
        for name in names:
            _atomic_copy(recovery / 'staged' / name, _path(root, name))
        for name in names:
            target = _path(root, name)
            _integrity(target)
            if _digest(target) != _digest(recovery / 'staged' / name):
                raise RuntimeError(f'Restored file checksum mismatch: {name}')
        # Only remove the startup block after all entries verify. Keep old data.
        os.replace(recovery, root / ('restore-complete-' + ident))
        _fsync_dir(root)
        return names
    except BaseException:
        if journal.is_file():
            rollback_offline(root, confirmed_stopped=True)
        else:
            # No production target was changed yet. Preserve staging diagnostics.
            failed = root / ('restore-validation-failed-' + datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f'))
            os.replace(recovery, failed)
            _fsync_dir(root)
        raise


def purge_retired(root: Path, *, confirmed_stopped: bool = False) -> list[str]:
    """Remove only the retired standalone stores, never tables in shared databases."""
    if not confirmed_stopped:
        raise RuntimeError('Explicit confirmation that the bot is stopped is required.')
    root = root.resolve()
    if (root / RECOVERY_DIR).exists():
        raise RuntimeError('Resolve the pending restore before purging retired storage.')
    names = set(RETIRED_STORAGE) | {'noteam_state.json.tmp'}
    for name in RETIRED_STORAGE:
        if Path(name).suffix in SUFFIXES:
            names.update(name + suffix for suffix in ('-wal', '-shm', '-journal'))
    targets = []
    for name in sorted(names):
        path = root / name
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError(f'Not a regular retired storage file: {name}')
        if path.exists():
            targets.append(path)
    for path in targets:
        path.unlink()
    return [path.name for path in targets]


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=['backup', 'validate', 'restore', 'rollback', 'purge-retired'])
    parser.add_argument('archive', type=Path, nargs='?')
    parser.add_argument('--root', type=Path, default=Path.cwd())
    parser.add_argument('--confirm-stopped', action='store_true')
    args = parser.parse_args()
    if args.operation in ('backup', 'validate', 'restore') and args.archive is None:
        parser.error('archive path is required')
    if args.operation == 'backup':
        print(create_backup(args.root, args.archive))
    elif args.operation == 'validate':
        print(validate_backup(args.root, args.archive))
    elif args.operation == 'restore':
        print(restore_offline(args.root, args.archive, confirmed_stopped=args.confirm_stopped))
    elif args.operation == 'purge-retired':
        print(purge_retired(args.root, confirmed_stopped=args.confirm_stopped))
    else:
        rollback_offline(args.root, confirmed_stopped=args.confirm_stopped)
        print('Rollback verified; original files restored or preserved.')


if __name__ == '__main__':
    main()
