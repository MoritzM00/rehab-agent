"""Filesystem helpers that enforce owner-only local permissions (0700 / 0600)."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

PRIVATE_DIR_MODE = 0o700
PRIVATE_FILE_MODE = 0o600


def ensure_private_dir(path: Path) -> Path:
    """Create a directory (and parents) and enforce owner-only 0700 permissions."""
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(PRIVATE_DIR_MODE)
    return path


def ensure_private_file(path: Path) -> None:
    """Enforce owner-only 0600 permissions on an existing file."""
    if path.exists():
        path.chmod(PRIVATE_FILE_MODE)


def ensure_private_sqlite_files(db_path: Path) -> None:
    """Enforce owner-only 0600 permissions on a SQLite DB and its WAL/SHM sidecars."""
    ensure_private_file(db_path)
    ensure_private_file(Path(f"{db_path}-wal"))
    ensure_private_file(Path(f"{db_path}-shm"))


def touch_private_file(path: Path) -> Path:
    """Ensure a file exists with owner-only 0600 permissions without truncating it."""
    ensure_private_dir(path.parent)
    if not path.exists():
        fd = os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, PRIVATE_FILE_MODE)
        os.close(fd)
    path.chmod(PRIVATE_FILE_MODE)
    return path


def append_private_line(path: Path, line: str) -> None:
    """Append a single UTF-8 line to a file, enforcing 0600 permissions."""
    if not path.exists():
        touch_private_file(path)
    else:
        ensure_private_file(path)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def write_private_file_atomic(target: Path, content: str, *, prefix: str = ".tmp-") -> None:
    """Atomically write UTF-8 text to target with owner-only 0600 permissions."""
    ensure_private_dir(target.parent)
    fd, tmp_name = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        tmp_path.chmod(PRIVATE_FILE_MODE)
        tmp_path.replace(target)
        target.chmod(PRIVATE_FILE_MODE)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
