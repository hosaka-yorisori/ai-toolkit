"""Cross-process advisory lock for the workspace.

Used to prevent the CLI (`run-once` from cron) and the MCP server from racing
on the same `replies/<safe_id>.json` files. SQLite's WAL mode handles DB
concurrency separately.
"""
from __future__ import annotations

import errno
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


class WorkspaceBusy(Exception):
    """Raised when another process holds the workspace lock."""


@contextmanager
def workspace_lock(lock_file: Path, *, blocking: bool = False) -> Iterator[None]:
    """File-based advisory lock.

    On Unix-likes uses fcntl; on Windows falls back to msvcrt. If `blocking`
    is False (default), raises WorkspaceBusy when the lock is held elsewhere.
    """
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_file), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        _acquire(fd, blocking=blocking)
        try:
            yield
        finally:
            _release(fd)
    finally:
        os.close(fd)


def _acquire(fd: int, *, blocking: bool) -> None:
    if os.name == "nt":  # pragma: no cover - Windows only
        import msvcrt
        mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK
        try:
            msvcrt.locking(fd, mode, 1)
        except OSError as e:
            raise WorkspaceBusy("Workspace is locked by another process") from e
    else:
        import fcntl
        flags = fcntl.LOCK_EX
        if not blocking:
            flags |= fcntl.LOCK_NB
        try:
            fcntl.flock(fd, flags)
        except OSError as e:
            if e.errno in (errno.EAGAIN, errno.EACCES):
                raise WorkspaceBusy("Workspace is locked by another process") from e
            raise


def _release(fd: int) -> None:
    if os.name == "nt":  # pragma: no cover - Windows only
        import msvcrt
        try:
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
    else:
        import fcntl
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
