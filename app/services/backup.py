"""A consistent snapshot of a SQLite database file for download.

Uses SQLite's own online-backup API, so the copy is complete and consistent
even while the app is serving other requests (copying the file with a plain
file copy could catch a write half-way)."""
from __future__ import annotations

import os
import sqlite3
import tempfile


class BackupError(Exception):
    """The snapshot could not be made (message is fit to show the user)."""


def make_snapshot(source_path: str) -> str:
    """Writes a snapshot of source_path to a new temporary file and returns its
    path. The caller deletes the file. Raises BackupError if the source is
    missing or the copy fails its integrity check."""
    if not source_path or not os.path.exists(source_path):
        raise BackupError("The database file was not found on this server.")
    fd, target = tempfile.mkstemp(prefix="backup-", suffix=".db")
    os.close(fd)
    try:
        src = sqlite3.connect(f"file:{source_path}?mode=ro", uri=True)
        try:
            dst = sqlite3.connect(target)
            try:
                src.backup(dst)
                result = dst.execute("PRAGMA quick_check").fetchone()
            finally:
                dst.close()
        finally:
            src.close()
        if not result or result[0] != "ok":
            raise BackupError("The snapshot failed its integrity check, so it was not offered. "
                              "The database may be damaged.")
    except BackupError:
        _remove(target)
        raise
    except sqlite3.Error as e:
        _remove(target)
        raise BackupError(f"The snapshot could not be made: {e}") from e
    return target


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def remove_file(path: str) -> None:
    _remove(path)
