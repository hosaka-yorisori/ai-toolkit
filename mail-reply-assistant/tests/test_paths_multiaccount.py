"""Tests for the account-aware UserPaths."""
from __future__ import annotations

from pathlib import Path

import pytest

from mail_reply_assistant.paths import UserPaths


def test_legacy_mode_no_account(tmp_path: Path) -> None:
    """UserPaths(root) with no account_email keeps the old layout."""
    p = UserPaths(root=tmp_path)
    assert p.workspace == tmp_path / "workspace"
    assert p.mails_dir == tmp_path / "workspace" / "mails"
    assert p.replies_dir == tmp_path / "workspace" / "replies"
    assert p.state_db == tmp_path / "state.sqlite"
    assert p.app_log == tmp_path / "logs" / "app.log"
    assert p.lock_file == tmp_path / ".lock"


def test_account_mode_isolates_under_accounts_dir(tmp_path: Path) -> None:
    p = UserPaths(root=tmp_path, account_email="info@acme.example.com")
    base = tmp_path / "accounts" / "info@acme.example.com"
    assert p.workspace == base / "workspace"
    assert p.mails_dir == base / "workspace" / "mails"
    assert p.replies_dir == base / "workspace" / "replies"
    assert p.state_db == base / "state.sqlite"
    assert p.app_log == base / "logs" / "app.log"
    assert p.lock_file == base / ".lock"
    assert p.policies_dir == base / "workspace" / "policies"
    assert p.templates_dir == base / "workspace" / "templates"
    assert p.claude_md == base / "workspace" / "CLAUDE.md"


def test_account_mode_two_accounts_are_distinct(tmp_path: Path) -> None:
    a = UserPaths(root=tmp_path, account_email="a@x.com")
    b = UserPaths(root=tmp_path, account_email="b@y.com")
    assert a.state_db != b.state_db
    assert a.workspace != b.workspace
    assert a.lock_file != b.lock_file


def test_ensure_creates_account_dirs(tmp_path: Path) -> None:
    p = UserPaths(root=tmp_path, account_email="a@x.com")
    p.ensure()
    assert p.mails_dir.is_dir()
    assert p.replies_dir.is_dir()
    assert p.replies_rejected_dir.is_dir()
    assert p.replies_done_dir.is_dir()
    assert p.policies_dir.is_dir()
    assert p.templates_dir.is_dir()
    assert p.logs_dir.is_dir()


def test_config_file_is_at_root_not_per_account(tmp_path: Path) -> None:
    """config.yaml is shared across accounts; only data is isolated."""
    a = UserPaths(root=tmp_path, account_email="a@x.com")
    b = UserPaths(root=tmp_path, account_email="b@y.com")
    assert a.config_file == tmp_path / "config.yaml"
    assert a.config_file == b.config_file


def test_setup_logging_rebinds_when_path_changes(tmp_path: Path) -> None:
    """Long-lived processes (like MCP server) must not stick to the first
    account's log file when switching accounts."""
    import logging
    from logging.handlers import TimedRotatingFileHandler
    from mail_reply_assistant.logger import LOGGER_NAME, setup_logging

    log_a = tmp_path / "a" / "app.log"
    log_b = tmp_path / "b" / "app.log"

    setup_logging(log_a, level="INFO", retain_days=7)
    logger = logging.getLogger(LOGGER_NAME)
    files_after_a = {
        h.baseFilename for h in logger.handlers
        if isinstance(h, TimedRotatingFileHandler)
    }
    assert files_after_a == {str(log_a)}

    setup_logging(log_b, level="INFO", retain_days=7)
    files_after_b = {
        h.baseFilename for h in logger.handlers
        if isinstance(h, TimedRotatingFileHandler)
    }
    assert files_after_b == {str(log_b)}, (
        "logger should rebind to the new log file when switching accounts"
    )

    # Calling again with the same path should NOT add another handler
    setup_logging(log_b, level="INFO", retain_days=7)
    files_after_b2 = {
        h.baseFilename for h in logger.handlers
        if isinstance(h, TimedRotatingFileHandler)
    }
    assert files_after_b2 == {str(log_b)}
