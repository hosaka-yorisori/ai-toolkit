"""Tests for draft_editor — local edits and re-validation."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from mail_reply_assistant.config import (
    AgentConfig,
    ClaudeConfig,
    Config,
    LoggingConfig,
    MailConfig,
)
from mail_reply_assistant.draft_editor import (
    DraftEditError,
    locate_reply,
    restore_rejected,
    revalidate,
    update_reply,
)
from mail_reply_assistant.paths import UserPaths
from mail_reply_assistant.reply_schema import Reply
from mail_reply_assistant.state_store import (
    STATUS_DRAFT_CREATED,
    STATUS_GENERATED,
    STATUS_VALIDATED,
    STATUS_VALIDATION_FAILED,
    StateStore,
)


def _make_paths(tmp_path: Path) -> UserPaths:
    p = UserPaths(root=tmp_path)
    p.ensure()
    # Drop a forbidden_phrases.yaml so revalidate has policies to read.
    (p.policies_dir).mkdir(parents=True, exist_ok=True)
    (p.policies_dir / "forbidden_phrases.yaml").write_text(
        "forbidden_phrases:\n  - 必ず対応します\n  - 添付を確認しました\n",
        encoding="utf-8",
    )
    return p


def _make_config() -> Config:
    return Config(
        mail=MailConfig(email="me@example.com"),
        agent=AgentConfig(),
        claude=ClaudeConfig(),
        logging=LoggingConfig(),
    )


def _make_store(tmp_path: Path) -> StateStore:
    return StateStore(tmp_path / "state.sqlite")


def _seed_mail(paths: UserPaths, safe_id: str, *, from_addr: str = "alice@example.com",
               subject: str = "問い合わせの件", has_attachment: bool = False) -> Path:
    md = f"""# Original Email

## Metadata

- Message-ID: <{safe_id}@example.com>
- Date: Mon, 1 Jan 2024 09:00:00 +0900
- From: Alice <{from_addr}>
- To: me@example.com
- Subject: {subject}
- IMAP-UID: 1
- Has-Attachment: {'true' if has_attachment else 'false'}
- Truncated: false

## Body

```text
よろしくお願いいたします。
```
"""
    p = paths.mails_dir / f"{safe_id}.md"
    p.write_text(md, encoding="utf-8")
    return p


def _seed_active_reply(paths: UserPaths, safe_id: str, **overrides) -> Path:
    base = {
        "source_file": f"mails/{safe_id}.md",
        "original_message_id": f"<{safe_id}@example.com>",
        "requires_reply": True,
        "risk_level": "low",
        "category": "inquiry",
        "should_create_draft": True,
        "reason": "通常の問い合わせ",
        "missing_information": [],
        "to": "alice@example.com",
        "subject": "Re: 問い合わせの件",
        "body": "確認のうえご連絡いたします。",
    }
    base.update(overrides)
    p = paths.replies_dir / f"{safe_id}.json"
    p.write_text(json.dumps(base, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def _seed_db(store: StateStore, safe_id: str, status: str = STATUS_GENERATED) -> str:
    message_id = f"<{safe_id}@example.com>"
    store.insert_fetched(
        message_id=message_id,
        imap_uid="1",
        from_addr="alice@example.com",
        subject_hash="abc",
        safe_id=safe_id,
        has_attachment=False,
    )
    if status != "fetched":
        store.update_status(message_id, status)
    return message_id


def test_update_reply_resets_status_to_generated(tmp_path: Path) -> None:
    paths = _make_paths(tmp_path)
    store = _make_store(tmp_path)
    _seed_mail(paths, "abc")
    _seed_active_reply(paths, "abc")
    _seed_db(store, "abc", status=STATUS_VALIDATED)

    patched = update_reply(paths, store, "abc", body="新しい本文です。")
    assert patched.body == "新しい本文です。"
    row = store.get_by_safe_id("abc")
    assert row["status"] == STATUS_GENERATED
    assert row["last_edited_at"] is not None


def test_update_reply_rejects_done_state(tmp_path: Path) -> None:
    paths = _make_paths(tmp_path)
    store = _make_store(tmp_path)
    _seed_mail(paths, "abc")
    paths.replies_done_dir.mkdir(parents=True, exist_ok=True)
    done_path = paths.replies_done_dir / "abc.json"
    done_path.write_text(
        json.dumps({
            "source_file": "mails/abc.md",
            "original_message_id": "<abc@example.com>",
            "requires_reply": True,
            "risk_level": "low",
            "category": "inquiry",
            "should_create_draft": True,
            "reason": "x",
            "missing_information": [],
            "to": "alice@example.com",
            "subject": "Re: 問い合わせの件",
            "body": "ok",
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    _seed_db(store, "abc", status=STATUS_DRAFT_CREATED)

    with pytest.raises(DraftEditError):
        update_reply(paths, store, "abc", body="x")


def test_revalidate_passes_for_good_reply(tmp_path: Path) -> None:
    paths = _make_paths(tmp_path)
    store = _make_store(tmp_path)
    config = _make_config()
    _seed_mail(paths, "abc")
    _seed_active_reply(paths, "abc")
    _seed_db(store, "abc", status=STATUS_GENERATED)

    outcome = revalidate(paths, store, config, "abc")
    assert outcome.ok, outcome.reasons
    row = store.get_by_safe_id("abc")
    assert row["status"] == STATUS_VALIDATED


def test_revalidate_rejects_forbidden_phrase(tmp_path: Path) -> None:
    paths = _make_paths(tmp_path)
    store = _make_store(tmp_path)
    config = _make_config()
    _seed_mail(paths, "abc")
    _seed_active_reply(paths, "abc", body="必ず対応します。")
    _seed_db(store, "abc", status=STATUS_GENERATED)

    outcome = revalidate(paths, store, config, "abc")
    assert not outcome.ok
    row = store.get_by_safe_id("abc")
    assert row["status"] == STATUS_VALIDATION_FAILED
    assert (paths.replies_rejected_dir / "abc.json").exists()


def test_restore_rejected_round_trip(tmp_path: Path) -> None:
    paths = _make_paths(tmp_path)
    store = _make_store(tmp_path)
    config = _make_config()
    _seed_mail(paths, "abc")
    _seed_active_reply(paths, "abc", body="必ず対応します。")  # forbidden
    _seed_db(store, "abc", status=STATUS_GENERATED)

    revalidate(paths, store, config, "abc")  # rejects
    assert (paths.replies_rejected_dir / "abc.json").exists()

    restored = restore_rejected(paths, store, "abc")
    assert (paths.replies_dir / "abc.json").exists()
    assert not (paths.replies_rejected_dir / "abc.json").exists()
    row = store.get_by_safe_id("abc")
    assert row["status"] == STATUS_GENERATED
    assert restored.body  # still has the bad body — user must fix and revalidate


def test_locate_reply_states(tmp_path: Path) -> None:
    paths = _make_paths(tmp_path)
    assert locate_reply(paths, "missing").state == "missing"

    _seed_active_reply(paths, "abc")
    assert locate_reply(paths, "abc").state == "active"

    paths.replies_rejected_dir.mkdir(parents=True, exist_ok=True)
    rej = paths.replies_rejected_dir / "rej.json"
    rej.write_text("{}", encoding="utf-8")
    assert locate_reply(paths, "rej").state == "rejected"

    paths.replies_done_dir.mkdir(parents=True, exist_ok=True)
    dn = paths.replies_done_dir / "done.json"
    dn.write_text("{}", encoding="utf-8")
    assert locate_reply(paths, "done").state == "done"
