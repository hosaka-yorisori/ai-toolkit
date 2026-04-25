"""Tests for schema-drift hardening (Phase 4).

Cover three layers:
  A. MCP / draft_editor surface malformed JSON as structured errors instead of
     unhandled `ValidationError`.
  B. `quarantine_malformed` MCP tool moves a bad JSON to `_rejected/` and
     marks DB `validation_failed`.
  C. (CLI generate auto-validate is exercised in test_cli_multiaccount once
     wired via real Claude — here we just verify `_safe_load_reply` and
     `quarantine_malformed` independently of Claude.)
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from mail_reply_assistant import draft_editor, mcp_server
from mail_reply_assistant.config import AccountConfig, add_or_replace_account
from mail_reply_assistant.draft_editor import DraftEditError, _safe_load_reply
from mail_reply_assistant.paths import UserPaths
from mail_reply_assistant.state_store import (
    STATUS_GENERATED,
    STATUS_VALIDATION_FAILED,
    StateStore,
)


# --- shared helpers --------------------------------------------------------


def _seed(tmp_path: Path, monkeypatch, *emails: str) -> None:
    monkeypatch.setattr("mail_reply_assistant.paths.DEFAULT_USER_ROOT", tmp_path)
    cfg = tmp_path / "config.yaml"
    for email in emails:
        add_or_replace_account(
            cfg,
            AccountConfig(
                email=email,
                imap_host="imap.example.com",
                imap_port=993,
                imap_ssl=True,
                inbox_folder="INBOX",
                drafts_folder="Drafts",
            ),
        )


def _call(name, **kwargs):
    func = getattr(mcp_server, name)
    inner = getattr(func, "fn", func)
    return inner(**kwargs)


def _seed_account_with_malformed_reply(paths: UserPaths, safe_id: str = "bad") -> None:
    """Insert a DB row + write a malformed reply JSON for that safe_id."""
    paths.ensure()
    store = StateStore(paths.state_db)
    store.insert_fetched(
        message_id=f"<{safe_id}@example.com>",
        imap_uid="1",
        from_addr="alice@example.com",
        subject_hash="x",
        safe_id=safe_id,
        has_attachment=False,
    )
    store.update_status(f"<{safe_id}@example.com>", STATUS_GENERATED)

    # Reply JSON missing required fields and using forbidden extras + null fields.
    bad_payload = {
        "safe_id": safe_id,  # extra field, schema forbids
        "to": None,           # null instead of string
        "subject": None,
        "body": None,
        "missing_information": [],
        # source_file and original_message_id intentionally absent
    }
    (paths.replies_dir / f"{safe_id}.json").write_text(
        json.dumps(bad_payload, ensure_ascii=False), encoding="utf-8"
    )


# --- Layer A: _safe_load_reply ---------------------------------------------


def test_safe_load_reply_rejects_extra_field(tmp_path: Path) -> None:
    p = tmp_path / "r.json"
    p.write_text(json.dumps({"safe_id": "x"}), encoding="utf-8")  # missing required + extra
    with pytest.raises(DraftEditError, match="malformed reply JSON"):
        _safe_load_reply(p)


def test_safe_load_reply_rejects_null_strings(tmp_path: Path) -> None:
    p = tmp_path / "r.json"
    p.write_text(
        json.dumps({
            "source_file": "mails/x.md",
            "original_message_id": "<x@e>",
            "requires_reply": False,
            "risk_level": "low",
            "category": "x",
            "should_create_draft": False,
            "reason": "x",
            "missing_information": [],
            "to": None,  # invalid
            "subject": None,
            "body": None,
        }),
        encoding="utf-8",
    )
    with pytest.raises(DraftEditError, match="malformed reply JSON"):
        _safe_load_reply(p)


def test_safe_load_reply_accepts_valid_json(tmp_path: Path) -> None:
    p = tmp_path / "r.json"
    p.write_text(
        json.dumps({
            "source_file": "mails/x.md",
            "original_message_id": "<x@e>",
            "requires_reply": False,
            "risk_level": "low",
            "category": "x",
            "should_create_draft": False,
            "reason": "no reply needed",
            "missing_information": [],
            "to": "",
            "subject": "",
            "body": "",
        }),
        encoding="utf-8",
    )
    reply = _safe_load_reply(p)
    assert reply.requires_reply is False


# --- Layer A: MCP get_reply returns structured error -----------------------


def test_get_reply_returns_structured_error_for_malformed(
    tmp_path: Path, monkeypatch
) -> None:
    _seed(tmp_path, monkeypatch, "me@example.com")
    paths = UserPaths(root=tmp_path, account_email="me@example.com")
    _seed_account_with_malformed_reply(paths, safe_id="bad")

    out = _call("get_reply", account="me@example.com", safe_id="bad")
    assert out["error"] == "malformed_reply_json"
    assert "malformed reply JSON" in out["details"]
    assert "quarantine_malformed" in out["hint"]
    assert out["account"] == "me@example.com"
    # The original file should NOT have been touched by a read tool.
    assert (paths.replies_dir / "bad.json").exists()


# --- Layer A: MCP create_draft returns structured error --------------------


def test_create_draft_returns_structured_error_for_malformed(
    tmp_path: Path, monkeypatch
) -> None:
    _seed(tmp_path, monkeypatch, "me@example.com")
    paths = UserPaths(root=tmp_path, account_email="me@example.com")
    _seed_account_with_malformed_reply(paths, safe_id="bad")

    out = _call("create_draft", account="me@example.com", safe_id="bad")
    assert out.get("error") == "malformed_reply_json"
    assert "quarantine_malformed" in out["hint"]
    # Should NOT have moved the file (atomicity: failure leaves disk untouched).
    assert (paths.replies_dir / "bad.json").exists()


# --- Layer A.3: quarantine_malformed ---------------------------------------


def test_quarantine_malformed_moves_to_rejected_and_updates_db(
    tmp_path: Path, monkeypatch
) -> None:
    _seed(tmp_path, monkeypatch, "me@example.com")
    paths = UserPaths(root=tmp_path, account_email="me@example.com")
    _seed_account_with_malformed_reply(paths, safe_id="bad")

    out = _call("quarantine_malformed", account="me@example.com", safe_id="bad")
    assert out["ok"] is True
    assert out["safe_id"] == "bad"
    # File moved
    assert not (paths.replies_dir / "bad.json").exists()
    assert (paths.replies_rejected_dir / "bad.json").exists()
    # DB updated
    store = StateStore(paths.state_db)
    row = store.get_by_safe_id("bad")
    assert row["status"] == STATUS_VALIDATION_FAILED


def test_quarantine_malformed_handles_missing_active_file(
    tmp_path: Path, monkeypatch
) -> None:
    _seed(tmp_path, monkeypatch, "me@example.com")
    paths = UserPaths(root=tmp_path, account_email="me@example.com")
    paths.ensure()
    # Don't seed any reply JSON — simulates re-quarantine after first call.
    out = _call("quarantine_malformed", account="me@example.com", safe_id="ghost")
    assert out["ok"] is False
    assert "no active reply" in out["error"]


def test_quarantine_malformed_unknown_account(tmp_path: Path, monkeypatch) -> None:
    _seed(tmp_path, monkeypatch, "me@example.com")
    out = _call("quarantine_malformed", account="zzz@nope.com", safe_id="bad")
    assert "error" in out
    assert "unknown account" in out["error"].lower()
