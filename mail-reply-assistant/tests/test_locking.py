"""Tests for the workspace advisory lock."""
from __future__ import annotations

import multiprocessing
import time
from pathlib import Path

import pytest

from mail_reply_assistant.locking import WorkspaceBusy, workspace_lock


def test_lock_is_exclusive_within_process(tmp_path: Path) -> None:
    lock_file = tmp_path / ".lock"
    with workspace_lock(lock_file):
        with pytest.raises(WorkspaceBusy):
            with workspace_lock(lock_file):  # same process re-entry — non-blocking
                pass


def _hold_lock(lock_path: str, ready_signal, hold_seconds: float) -> None:
    with workspace_lock(Path(lock_path)):
        ready_signal.set()
        time.sleep(hold_seconds)


def test_lock_blocks_other_process(tmp_path: Path) -> None:
    lock_file = tmp_path / ".lock"
    ready = multiprocessing.Event()
    proc = multiprocessing.Process(
        target=_hold_lock, args=(str(lock_file), ready, 0.5)
    )
    proc.start()
    try:
        assert ready.wait(timeout=3), "child failed to acquire lock"
        with pytest.raises(WorkspaceBusy):
            with workspace_lock(lock_file):
                pass
    finally:
        proc.join(timeout=3)
