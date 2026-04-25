"""Tests for the MCP server's multi-account behavior (handler-level, no stdio)."""
from __future__ import annotations

from pathlib import Path

import pytest

from mail_reply_assistant import mcp_server
from mail_reply_assistant.config import AccountConfig, add_or_replace_account


def _seed(tmp_path: Path, monkeypatch, *emails: str) -> None:
    monkeypatch.setattr(
        "mail_reply_assistant.paths.DEFAULT_USER_ROOT", tmp_path
    )
    cfg = tmp_path / "config.yaml"
    for email in emails:
        add_or_replace_account(cfg, AccountConfig(
            email=email, imap_host="imap.example.com", imap_port=993,
            imap_ssl=True, inbox_folder="INBOX", drafts_folder="Drafts",
            label=email.split("@")[0],
        ))


def _call(name, **kwargs):
    func = getattr(mcp_server, name)
    inner = getattr(func, "fn", func)
    return inner(**kwargs)


def test_list_accounts_returns_minimal_info(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch, "a@x.com", "b@y.com")
    out = _call("list_accounts")
    assert {"email", "label"} <= set(out[0].keys())
    # No password, host, or other internals leaked
    assert "imap_host" not in out[0]
    assert "imap_port" not in out[0]
    assert {a["email"] for a in out} == {"a@x.com", "b@y.com"}


def test_ctx_unknown_account_raises(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch, "a@x.com")
    with pytest.raises(Exception):  # ConfigError surfaces here
        mcp_server._ctx("nope@x.com")


def test_ctx_returns_per_account_paths(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch, "a@x.com", "b@y.com")
    cfg_a, paths_a, _ = mcp_server._ctx("a@x.com")
    cfg_b, paths_b, _ = mcp_server._ctx("b@y.com")
    assert cfg_a.mail.email == "a@x.com"
    assert cfg_b.mail.email == "b@y.com"
    assert paths_a.state_db != paths_b.state_db
    assert "a@x.com" in str(paths_a.state_db)
    assert "b@y.com" in str(paths_b.state_db)


from mail_reply_assistant.state_store import STATUS_FETCHED, StateStore


def _seed_account_with_a_mail(paths_a):
    """Insert one fetched mail into account A's state DB and write a markdown file."""
    paths_a.ensure()
    store = StateStore(paths_a.state_db)
    store.insert_fetched(
        message_id="<m-a@x>", imap_uid="1", from_addr="x@y.z",
        subject_hash="h", safe_id="ma", has_attachment=False,
    )
    (paths_a.mails_dir / "ma.md").write_text(
        '# Original Email\n\n'
        '## Metadata\n\n'
        '- Message-ID: <m-a@x>\n'
        '- Date: today\n'
        '- From: x@y.z\n'
        '- To: a@x.com\n'
        '- Subject: hello\n'
        '- IMAP-UID: 1\n'
        '- Has-Attachment: false\n'
        '- Truncated: false\n\n'
        '## Body\n\n'
        '```text\n'
        'hi\n'
        '```\n',
        encoding="utf-8",
    )


def test_list_mails_isolates_by_account(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch, "a@x.com", "b@y.com")
    _, paths_a, _ = mcp_server._ctx("a@x.com")
    _seed_account_with_a_mail(paths_a)

    a_rows = _call("list_mails", account="a@x.com")
    b_rows = _call("list_mails", account="b@y.com")
    assert {r["safe_id"] for r in a_rows} == {"ma"}
    assert b_rows == []
    # Account is echoed back
    assert a_rows[0]["account"] == "a@x.com"


def test_get_mail_unknown_account_returns_error(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch, "a@x.com")
    out = _call("get_mail", account="zzz@nope.com", safe_id="anything")
    assert "error" in out
    assert "unknown account" in out["error"].lower()


def test_get_mail_safe_id_from_other_account_returns_not_found(tmp_path, monkeypatch):
    """Cross-account safe_id leak attempt returns clean 'not found', not other account's data."""
    _seed(tmp_path, monkeypatch, "a@x.com", "b@y.com")
    _, paths_a, _ = mcp_server._ctx("a@x.com")
    _seed_account_with_a_mail(paths_a)

    out = _call("get_mail", account="b@y.com", safe_id="ma")
    assert "error" in out  # not the markdown of account A
    assert "ma" not in out.get("markdown", "")
