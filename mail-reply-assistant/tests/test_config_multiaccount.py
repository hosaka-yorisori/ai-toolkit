"""Tests for multi-account config.yaml schema."""
from __future__ import annotations

from pathlib import Path

import pytest

from mail_reply_assistant.config import (
    AccountConfig,
    ConfigError,
    add_or_replace_account,
    list_account_emails,
    load_account_config,
    remove_account_from_config,
)


def _write(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    return path


def test_load_single_account_uses_defaults(tmp_path: Path) -> None:
    cfg = _write(tmp_path / "c.yaml", """
accounts:
  - email: a@x.com
    imap_host: imap.x.com
    imap_port: 993
    imap_ssl: true
    inbox_folder: INBOX
    drafts_folder: Drafts
defaults:
  agent:
    max_emails_per_run: 5
    fetch_lookback_days: 14
  logging:
    level: WARNING
""")
    c = load_account_config(cfg, "a@x.com")
    assert c.mail.email == "a@x.com"
    assert c.mail.imap_host == "imap.x.com"
    assert c.agent.max_emails_per_run == 5
    assert c.agent.fetch_lookback_days == 14
    assert c.logging.level == "WARNING"


def test_account_override_beats_defaults(tmp_path: Path) -> None:
    cfg = _write(tmp_path / "c.yaml", """
accounts:
  - email: a@x.com
    imap_host: imap.x.com
    imap_port: 993
    imap_ssl: true
    inbox_folder: INBOX
    drafts_folder: Drafts
    agent:
      tone: casual
      fetch_lookback_days: 3
defaults:
  agent:
    tone: polite_concise
    fetch_lookback_days: 7
""")
    c = load_account_config(cfg, "a@x.com")
    assert c.agent.tone == "casual"
    assert c.agent.fetch_lookback_days == 3


def test_unknown_account_raises(tmp_path: Path) -> None:
    cfg = _write(tmp_path / "c.yaml", """
accounts:
  - email: a@x.com
    imap_host: h
    imap_port: 993
    imap_ssl: true
    inbox_folder: INBOX
    drafts_folder: Drafts
""")
    with pytest.raises(ConfigError, match="unknown account"):
        load_account_config(cfg, "nope@x.com")


def test_missing_config_file_raises(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_account_config(tmp_path / "nope.yaml", "a@x.com")


def test_list_account_emails(tmp_path: Path) -> None:
    cfg = _write(tmp_path / "c.yaml", """
accounts:
  - email: a@x.com
    imap_host: h
    imap_port: 993
    imap_ssl: true
    inbox_folder: INBOX
    drafts_folder: Drafts
  - email: b@y.com
    imap_host: h2
    imap_port: 993
    imap_ssl: true
    inbox_folder: INBOX
    drafts_folder: Drafts
    label: Beta
""")
    accs = list_account_emails(cfg)
    assert [a.email for a in accs] == ["a@x.com", "b@y.com"]
    assert accs[1].label == "Beta"


def test_add_or_replace_account_inserts(tmp_path: Path) -> None:
    cfg = tmp_path / "c.yaml"
    new_acc = AccountConfig(
        email="a@x.com", imap_host="h", imap_port=993, imap_ssl=True,
        inbox_folder="INBOX", drafts_folder="Drafts", label=None,
    )
    add_or_replace_account(cfg, new_acc)
    assert cfg.exists()
    accs = list_account_emails(cfg)
    assert [a.email for a in accs] == ["a@x.com"]
    # chmod 600 on new write
    import os
    assert oct(os.stat(cfg).st_mode)[-3:] == "600"


def test_add_or_replace_account_updates_existing(tmp_path: Path) -> None:
    cfg = tmp_path / "c.yaml"
    add_or_replace_account(cfg, AccountConfig(
        email="a@x.com", imap_host="old", imap_port=993, imap_ssl=True,
        inbox_folder="INBOX", drafts_folder="Drafts", label=None,
    ))
    add_or_replace_account(cfg, AccountConfig(
        email="a@x.com", imap_host="new", imap_port=993, imap_ssl=True,
        inbox_folder="INBOX", drafts_folder="Drafts", label="Alpha",
    ))
    accs = list_account_emails(cfg)
    assert len(accs) == 1
    c = load_account_config(cfg, "a@x.com")
    assert c.mail.imap_host == "new"
    assert accs[0].label == "Alpha"


def test_remove_account_deletes_entry(tmp_path: Path) -> None:
    cfg = tmp_path / "c.yaml"
    add_or_replace_account(cfg, AccountConfig(
        email="a@x.com", imap_host="h", imap_port=993, imap_ssl=True,
        inbox_folder="INBOX", drafts_folder="Drafts", label=None,
    ))
    add_or_replace_account(cfg, AccountConfig(
        email="b@y.com", imap_host="h", imap_port=993, imap_ssl=True,
        inbox_folder="INBOX", drafts_folder="Drafts", label=None,
    ))
    remove_account_from_config(cfg, "a@x.com")
    accs = list_account_emails(cfg)
    assert [a.email for a in accs] == ["b@y.com"]
