"""Tests for MCP tool handlers — invoked directly (no MCP transport).

We bypass the FastMCP wrapper by calling the underlying functions on the
module. The wrapper validates inputs/outputs at runtime; here we just exercise
the business logic.
"""
from __future__ import annotations

import json
from pathlib import Path

from mail_reply_assistant import mcp_server
from mail_reply_assistant.config import AccountConfig, add_or_replace_account
from mail_reply_assistant.paths import UserPaths


def _setup_user_root(tmp_path: Path, monkeypatch) -> UserPaths:
    """Create a tmp user root, register one account, return per-account UserPaths."""
    monkeypatch.setattr(
        "mail_reply_assistant.paths.DEFAULT_USER_ROOT", tmp_path
    )
    add_or_replace_account(
        tmp_path / "config.yaml",
        AccountConfig(
            email="me@example.com", imap_host="imap.example.com",
            imap_port=993, imap_ssl=True,
            inbox_folder="INBOX", drafts_folder="Drafts",
        ),
    )
    paths = UserPaths(root=tmp_path, account_email="me@example.com")
    paths.ensure()
    (paths.policies_dir / "forbidden_phrases.yaml").write_text(
        "forbidden_phrases:\n  - 必ず対応します\n", encoding="utf-8"
    )
    return paths


def _seed(paths: UserPaths, safe_id: str, *, body: str = "ご連絡いたします。") -> None:
    md = f"""# Original Email

## Metadata

- Message-ID: <{safe_id}@example.com>
- Date: Mon, 1 Jan 2024 09:00:00 +0900
- From: Alice <alice@example.com>
- To: me@example.com
- Subject: 問い合わせ
- IMAP-UID: 1
- Has-Attachment: false
- Truncated: false

## Body

```text
よろしくお願いします
```
"""
    (paths.mails_dir / f"{safe_id}.md").write_text(md, encoding="utf-8")
    reply = {
        "source_file": f"mails/{safe_id}.md",
        "original_message_id": f"<{safe_id}@example.com>",
        "requires_reply": True,
        "risk_level": "low",
        "category": "inquiry",
        "should_create_draft": True,
        "reason": "通常の問い合わせ",
        "missing_information": [],
        "to": "alice@example.com",
        "subject": "Re: 問い合わせ",
        "body": body,
    }
    (paths.replies_dir / f"{safe_id}.json").write_text(
        json.dumps(reply, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _call(tool_name: str, **kwargs):
    """Invoke a FastMCP-registered tool's underlying function directly."""
    func = getattr(mcp_server, tool_name)
    # FastMCP @tool decorator wraps the function but also keeps the original
    # accessible via .fn (in mcp>=1.x). Fallback: call directly.
    inner = getattr(func, "fn", func)
    return inner(**kwargs)


def test_get_mail_returns_markdown(tmp_path: Path, monkeypatch) -> None:
    paths = _setup_user_root(tmp_path, monkeypatch)
    from mail_reply_assistant.state_store import StateStore

    store = StateStore(paths.state_db)
    store.insert_fetched(
        message_id="<abc@example.com>",
        imap_uid="1",
        from_addr="alice@example.com",
        subject_hash="x",
        safe_id="abc",
        has_attachment=False,
    )
    _seed(paths, "abc")

    result = _call("get_mail", account="me@example.com", safe_id="abc")
    assert "Alice" in result["markdown"]
    assert result["db_record"]["status"] == "fetched"


def test_get_reply_active(tmp_path: Path, monkeypatch) -> None:
    paths = _setup_user_root(tmp_path, monkeypatch)
    from mail_reply_assistant.state_store import StateStore

    store = StateStore(paths.state_db)
    store.insert_fetched(
        message_id="<abc@example.com>",
        imap_uid="1",
        from_addr="alice@example.com",
        subject_hash="x",
        safe_id="abc",
        has_attachment=False,
    )
    _seed(paths, "abc")

    result = _call("get_reply", account="me@example.com", safe_id="abc")
    assert result["state"] == "active"
    assert result["reply"]["body"] == "ご連絡いたします。"


def test_update_reply_then_revalidate(tmp_path: Path, monkeypatch) -> None:
    paths = _setup_user_root(tmp_path, monkeypatch)
    from mail_reply_assistant.state_store import (
        STATUS_GENERATED,
        STATUS_VALIDATED,
        StateStore,
    )

    store = StateStore(paths.state_db)
    store.insert_fetched(
        message_id="<abc@example.com>",
        imap_uid="1",
        from_addr="alice@example.com",
        subject_hash="x",
        safe_id="abc",
        has_attachment=False,
    )
    store.update_status("<abc@example.com>", STATUS_GENERATED)
    _seed(paths, "abc")

    update = _call("update_reply", account="me@example.com", safe_id="abc", body="お手数ですが、ご確認をお願いいたします。")
    assert update["ok"]
    assert update["reply"]["body"].startswith("お手数")

    revalidate = _call("revalidate_reply", account="me@example.com", safe_id="abc")
    assert revalidate["ok"], revalidate

    row = store.get_by_safe_id("abc")
    assert row["status"] == STATUS_VALIDATED


def test_update_reply_with_forbidden_phrase_then_revalidate_rejects(
    tmp_path: Path, monkeypatch
) -> None:
    paths = _setup_user_root(tmp_path, monkeypatch)
    from mail_reply_assistant.state_store import (
        STATUS_GENERATED,
        STATUS_VALIDATION_FAILED,
        StateStore,
    )

    store = StateStore(paths.state_db)
    store.insert_fetched(
        message_id="<abc@example.com>",
        imap_uid="1",
        from_addr="alice@example.com",
        subject_hash="x",
        safe_id="abc",
        has_attachment=False,
    )
    store.update_status("<abc@example.com>", STATUS_GENERATED)
    _seed(paths, "abc")

    _call("update_reply", account="me@example.com", safe_id="abc", body="必ず対応します。")
    revalidate = _call("revalidate_reply", account="me@example.com", safe_id="abc")
    assert not revalidate["ok"]
    assert any("forbidden_phrase" in r for r in revalidate["reasons"])

    row = store.get_by_safe_id("abc")
    assert row["status"] == STATUS_VALIDATION_FAILED


def test_get_validation_outcome_does_not_change_state(tmp_path: Path, monkeypatch) -> None:
    paths = _setup_user_root(tmp_path, monkeypatch)
    from mail_reply_assistant.state_store import STATUS_GENERATED, StateStore

    store = StateStore(paths.state_db)
    store.insert_fetched(
        message_id="<abc@example.com>",
        imap_uid="1",
        from_addr="alice@example.com",
        subject_hash="x",
        safe_id="abc",
        has_attachment=False,
    )
    store.update_status("<abc@example.com>", STATUS_GENERATED)
    _seed(paths, "abc")

    outcome = _call("get_validation_outcome", account="me@example.com", safe_id="abc")
    assert outcome["ok"]
    # Still in generated state — get_ tool must not change anything.
    row = store.get_by_safe_id("abc")
    assert row["status"] == STATUS_GENERATED


def test_list_mails_filters_by_status(tmp_path: Path, monkeypatch) -> None:
    paths = _setup_user_root(tmp_path, monkeypatch)
    from mail_reply_assistant.state_store import (
        STATUS_DRAFT_CREATED,
        STATUS_FETCHED,
        StateStore,
    )

    store = StateStore(paths.state_db)
    store.insert_fetched(
        message_id="<a@example.com>",
        imap_uid="1",
        from_addr="alice@example.com",
        subject_hash="x",
        safe_id="aaa",
        has_attachment=False,
    )
    store.insert_fetched(
        message_id="<b@example.com>",
        imap_uid="2",
        from_addr="bob@example.com",
        subject_hash="y",
        safe_id="bbb",
        has_attachment=False,
    )
    store.update_status("<b@example.com>", STATUS_DRAFT_CREATED, imap_draft_uid="1234")

    fetched_only = _call("list_mails", account="me@example.com", status=[STATUS_FETCHED])
    assert {r["safe_id"] for r in fetched_only} == {"aaa"}

    drafted = _call("list_mails", account="me@example.com", status=[STATUS_DRAFT_CREATED])
    assert {r["safe_id"] for r in drafted} == {"bbb"}
    # UID must be masked in output.
    assert drafted[0]["imap_draft_uid"].startswith("***")


def test_list_mails_default_includes_draft_created(tmp_path: Path, monkeypatch) -> None:
    """No status filter should return ALL records, including draft_created."""
    paths = _setup_user_root(tmp_path, monkeypatch)
    from mail_reply_assistant.state_store import (
        STATUS_DRAFT_CREATED,
        STATUS_VALIDATION_FAILED,
        StateStore,
    )

    store = StateStore(paths.state_db)
    store.insert_fetched(
        message_id="<a@example.com>",
        imap_uid="1",
        from_addr="alice@example.com",
        subject_hash="x",
        safe_id="aaa",
        has_attachment=False,
    )
    store.insert_fetched(
        message_id="<b@example.com>",
        imap_uid="2",
        from_addr="bob@example.com",
        subject_hash="y",
        safe_id="bbb",
        has_attachment=False,
    )
    store.update_status("<a@example.com>", STATUS_VALIDATION_FAILED)
    store.update_status("<b@example.com>", STATUS_DRAFT_CREATED, imap_draft_uid="42")

    rows = _call("list_mails", account="me@example.com")
    assert {r["safe_id"] for r in rows} == {"aaa", "bbb"}, (
        "default list must include draft_created (not just pending)"
    )


def test_resolve_safe_id_by_imap_uid_and_in_reply_to(tmp_path: Path, monkeypatch) -> None:
    """Verify the cross-reference helper used by list_imap_drafts."""
    paths = _setup_user_root(tmp_path, monkeypatch)
    from mail_reply_assistant.mcp_server import _resolve_safe_id
    from mail_reply_assistant.state_store import STATUS_DRAFT_CREATED, StateStore

    store = StateStore(paths.state_db)
    # Two records:
    #  - 'with_uid': has imap_draft_uid="42" (modern flow)
    #  - 'legacy':   no imap_draft_uid (pre-feature draft) but matches via In-Reply-To
    store.insert_fetched(
        message_id="<orig-with-uid@example.com>",
        imap_uid="100",
        from_addr="alice@example.com",
        subject_hash="x",
        safe_id="with_uid",
        has_attachment=False,
    )
    store.update_status(
        "<orig-with-uid@example.com>", STATUS_DRAFT_CREATED, imap_draft_uid="42"
    )

    store.insert_fetched(
        message_id="<orig-legacy@example.com>",
        imap_uid="200",
        from_addr="bob@example.com",
        subject_hash="y",
        safe_id="legacy",
        has_attachment=False,
    )
    store.update_status("<orig-legacy@example.com>", STATUS_DRAFT_CREATED)

    # Match by UID
    s = _resolve_safe_id(store, {"uid": "42", "in_reply_to": ""})
    assert s == "with_uid"

    # Match by In-Reply-To (legacy draft, then auto-backfill the UID)
    s = _resolve_safe_id(
        store, {"uid": "999", "in_reply_to": "<orig-legacy@example.com>"}
    )
    assert s == "legacy"
    row = store.get_by_safe_id("legacy")
    assert row["imap_draft_uid"] == "999", "UID should be backfilled after In-Reply-To match"

    # No match: returns None
    s = _resolve_safe_id(store, {"uid": "777", "in_reply_to": "<unknown@x>"})
    assert s is None


def test_retry_errors_resets_error_rows(tmp_path: Path, monkeypatch) -> None:
    paths = _setup_user_root(tmp_path, monkeypatch)
    from mail_reply_assistant.state_store import (
        STATUS_ERROR,
        STATUS_FETCHED,
        STATUS_GENERATED,
        StateStore,
    )

    store = StateStore(paths.state_db)
    store.insert_fetched(
        message_id="<a@example.com>",
        imap_uid="1",
        from_addr="alice@example.com",
        subject_hash="x",
        safe_id="aaa",
        has_attachment=False,
    )
    store.insert_fetched(
        message_id="<b@example.com>",
        imap_uid="2",
        from_addr="bob@example.com",
        subject_hash="y",
        safe_id="bbb",
        has_attachment=False,
    )
    store.update_status("<a@example.com>", STATUS_ERROR)
    store.update_status("<b@example.com>", STATUS_GENERATED)

    result = _call("retry_errors", account="me@example.com")
    assert result["ok"]
    assert result["reset_count"] == 1

    assert store.get_by_safe_id("aaa")["status"] == STATUS_FETCHED
    # Non-error row left alone.
    assert store.get_by_safe_id("bbb")["status"] == STATUS_GENERATED


def test_retry_errors_no_op_returns_zero(tmp_path: Path, monkeypatch) -> None:
    _setup_user_root(tmp_path, monkeypatch)
    result = _call("retry_errors", account="me@example.com")
    assert result["ok"]
    assert result["reset_count"] == 0
