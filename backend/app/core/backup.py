"""Stdlib snapshots of the application's on-disk JSON state.

``create_backup(dest_dir)`` publishes a complete snapshot in the exact supplied
directory (new or empty), returning its ``{ts, files}`` manifest. Missing state
files are omitted. Only the fixed basenames in ``STATE_FILES`` are eligible;
environment overrides and state outside ``backend/data`` are intentionally not
followed. The optional audit file uses the convention ``audit_log.jsonl`` and
normal snapshots retain its last 1,000 lines. In-memory/SQLite state is excluded.

``verify_backup(directory)`` returns ``{ok, manifest, errors}``; verification
checks manifest structure, allowed paths, regular files, sizes and SHA-256.
``restore_backup(directory, only=None)`` verifies the *entire* snapshot before
writing, then returns ``{restored, safety_backup}``. ``only`` is a basename or
an iterable of basenames; an empty iterable is a no-op. Safety snapshots live
under ``backend/data/.backup-safety`` and preserve full current files, including
the audit log. ``list_backups(root)`` lists verified immediate child snapshots,
newest first, as manifest dictionaries with an additional ``path`` key.

Pause application writers before backup/restore and reload state afterwards:
replacement is atomic per file, not a transaction across files or in-memory
objects. A failed restore retains its safety snapshot for manual recovery.
Hashes detect corruption, not malicious replacement of both data and manifest.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import uuid


DATA_DIR = Path(__file__).resolve().parents[2] / "data"
STATE_FILES = frozenset({
    "paper_state.json", "strategy_manager_state.json",
    "strategy_candidates.json", "audit_log.jsonl",
})
AUDIT_TAIL_LINES = 1000
_MANIFEST = "manifest.json"


def _directory(path):
    """Reject symlinked directories/ancestors rather than resolve through them."""
    path = Path(os.path.abspath(path))
    if path != path.resolve():
        raise ValueError("Symlinked directory is not allowed: {}".format(path))
    if path.exists() and not path.is_dir():
        raise ValueError("Expected a directory: {}".format(path))
    return path


def _basename(name):
    if not isinstance(name, str) or name not in STATE_FILES:
        raise ValueError("State path is not an allowed basename: {!r}".format(name))
    return name


def _regular(path, missing_ok=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        if missing_ok:
            return None
        raise
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Expected a regular, non-symlink file: {}".format(path))
    return info


def _read(path, tail=False):
    before = _regular(path)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode)
                or (info.st_dev, info.st_ino) != (before.st_dev, before.st_ino)):
            raise ValueError("File changed while opening: {}".format(path))
        return b"".join(deque(stream, maxlen=AUDIT_TAIL_LINES)) if tail else stream.read()


def _write(path, content):
    # New private staging files only; publication uses a same-filesystem rename.
    with path.open("xb") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())


def _publish(dest_dir, contents):
    dest = _directory(dest_dir)
    if dest.exists() and any(dest.iterdir()):
        raise FileExistsError("Backup directory is not empty: {}".format(dest))
    dest.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".backup-", dir=dest.parent))
    try:
        manifest = {"ts": datetime.now(timezone.utc).isoformat(), "files": []}
        for name, content in sorted(contents.items()):
            _basename(name)
            _write(stage / name, content)
            manifest["files"].append({
                "path": name, "sha256": hashlib.sha256(content).hexdigest(),
                "bytes": len(content),
            })
        _write(stage / _MANIFEST, json.dumps(manifest, indent=2).encode("utf-8"))
        os.replace(stage, dest)
        return manifest
    finally:
        if stage.exists():
            shutil.rmtree(stage)


def _current(data_dir, audit_tail=False):
    contents = {}
    for name in sorted(STATE_FILES):
        path = data_dir / name
        if _regular(path, missing_ok=True) is not None:
            contents[name] = _read(path, tail=audit_tail and name == "audit_log.jsonl")
    return contents


def create_backup(dest_dir):
    """Atomically publish state files plus a SHA-256 manifest; omit missing files."""
    data = _directory(DATA_DIR)
    dest = _directory(dest_dir)
    if dest == data or dest in data.parents:
        raise ValueError("Backup directory cannot contain the state directory")
    return _publish(dest, _current(data, audit_tail=True))


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key: {}".format(key))
        result[key] = value
    return result


def _load_verified(directory):
    root = _directory(directory)
    manifest = json.loads(_read(root / _MANIFEST), object_pairs_hook=_unique_object)
    if (not isinstance(manifest, dict) or not isinstance(manifest.get("ts"), str)
            or not isinstance(manifest.get("files"), list)):
        raise ValueError("Invalid backup manifest")
    stamp = datetime.fromisoformat(manifest["ts"].replace("Z", "+00:00"))
    if stamp.utcoffset() is None:
        raise ValueError("Manifest timestamp must include a timezone")
    contents = {}
    for entry in manifest["files"]:
        if not isinstance(entry, dict):
            raise ValueError("Invalid manifest file entry")
        name = _basename(entry.get("path"))
        if name in contents:
            raise ValueError("Duplicate manifest path: {}".format(name))
        size, digest = entry.get("bytes"), entry.get("sha256")
        if (type(size) is not int or size < 0 or not isinstance(digest, str)
                or re.fullmatch(r"[0-9a-f]{64}", digest) is None):
            raise ValueError("Invalid file metadata: {}".format(name))
        content = _read(root / name)
        if len(content) != size or hashlib.sha256(content).hexdigest() != digest:
            raise ValueError("Backup integrity check failed: {}".format(name))
        contents[name] = content
    return manifest, contents


def verify_backup(directory):
    """Rehash every manifest entry, returning diagnostics instead of raising."""
    try:
        manifest, _ = _load_verified(directory)
    except (OSError, ValueError, TypeError, OverflowError, RecursionError) as exc:
        return {"ok": False, "manifest": None, "errors": [str(exc)]}
    return {"ok": True, "manifest": manifest, "errors": []}


def restore_backup(directory, only=None):
    """Verify all files, save a full safety snapshot, then replace selected files.

    Invalid manifests, unsafe paths and unknown selections raise ``ValueError``;
    filesystem errors propagate. Files absent from the snapshot are never deleted.
    If replacement fails, the exception includes the safety snapshot location.
    """
    try:
        _, contents = _load_verified(directory)
    except (OSError, ValueError, TypeError, OverflowError, RecursionError) as exc:
        raise ValueError("Backup verification failed: {}".format(exc)) from exc
    if only is None:
        selected = set(contents)
    else:
        names = [only] if isinstance(only, str) else list(only)
        selected = {_basename(name) for name in names}
        if selected.difference(contents):
            raise ValueError("Selected file is absent from backup")
    if not selected:
        return {"restored": [], "safety_backup": None}

    data = _directory(DATA_DIR)
    source = _directory(directory)
    if source == data or source in data.parents:
        raise ValueError("Cannot restore a snapshot over its own source files")
    originals = _current(data)  # Full audit log; abort on any unsafe current file.
    data.mkdir(parents=True, exist_ok=True)
    safety_root = _directory(data / ".backup-safety")
    safety = safety_root / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
                            + "-" + uuid.uuid4().hex)
    stage = Path(tempfile.mkdtemp(prefix=".restore-", dir=data))
    try:
        for name in sorted(selected):
            _write(stage / name, contents[name])
        _publish(safety, originals)  # Must finish before the first state replacement.
        try:
            for name in sorted(selected):
                _directory(data)
                _regular(data / name, missing_ok=True)
                os.replace(stage / name, data / name)
        except OSError as exc:
            raise OSError("Restore failed; safety backup: {}: {}".format(safety, exc)) from exc
    finally:
        shutil.rmtree(stage)
    return {"restored": sorted(selected), "safety_backup": str(safety)}


def list_backups(root):
    """List verified direct child snapshots, newest first; ignore incomplete ones."""
    root = _directory(root)
    if not root.exists():
        return []
    backups = []
    for child in sorted(root.iterdir()):
        if child.name.startswith(".") or child.is_symlink() or not child.is_dir():
            continue
        report = verify_backup(child)
        if report["ok"]:
            backups.append(dict(report["manifest"], path=str(child)))
    return sorted(backups, key=lambda item: datetime.fromisoformat(
        item["ts"].replace("Z", "+00:00")), reverse=True)
