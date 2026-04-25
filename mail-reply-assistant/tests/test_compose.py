"""Tests for compose.py — user-composed (non-reply) drafts."""
from __future__ import annotations

from pathlib import Path

import pytest

from mail_reply_assistant.compose import (
    COMPOSED_PREFIX,
    ComposeError,
    compose_draft,
    is_composed_safe_id,
)
from mail_reply_assistant.config import (
    AgentConfig,
    ClaudeConfig,
    Config,
    LoggingConfig,
    MailConfig,
)
from mail_reply_assistant.paths import UserPaths
from mail_reply_assistant.state_store import STATUS_DRAFT_CREATED, StateStore


def _make_paths(tmp_path: Path) -> UserPaths:
    p = UserPaths(root=tmp_path)
    p.ensure()
    (p.policies_dir / "forbidden_phrases.yaml").write_text(
        "forbidden_phrases:\n  - 必ず対応します\n", encoding="utf-8"
    )
    return p


def _make_config() -> Config:
    return Config(
        mail=MailConfig(email="me@example.com"),
        agent=AgentConfig(),
        claude=ClaudeConfig(),
        logging=LoggingConfig(),
    )


class _FakeAppend:
    """Patch out network calls so tests don't hit real IMAP."""

    def __init__(self, uid: str = "9999"):
        self.uid = uid
        self.calls: list[dict] = []

    def __call__(self, config, reply, mail_md_path, password):
        self.calls.append({"reply": reply, "mail_md_path": mail_md_path})
        return self.uid


def _patch_compose(monkeypatch, fake_uid: str = "9999") -> _FakeAppend:
    fake = _FakeAppend(uid=fake_uid)
    from mail_reply_assistant import compose as compose_mod

    monkeypatch.setattr(compose_mod, "append_draft_to_imap", fake)
    monkeypatch.setattr(
        compose_mod, "get_password", lambda email: "fake-password"
    )
    return fake


def test_compose_draft_happy_path(tmp_path: Path, monkeypatch) -> None:
    paths = _make_paths(tmp_path)
    store = StateStore(tmp_path / "state.sqlite")
    config = _make_config()
    fake = _patch_compose(monkeypatch, fake_uid="1234")

    outcome = compose_draft(
        config,
        paths,
        store,
        to="bob@example.com",
        subject="Project kickoff",
        body="お世話になっております。\nプロジェクト開始の件、ご連絡いたします。",
    )

    assert outcome.safe_id.startswith(COMPOSED_PREFIX)
    assert outcome.imap_uid == "1234"
    assert outcome.reply.to == "bob@example.com"
    assert outcome.reply.subject == "Project kickoff"

    # JSON moved to _done/
    done = paths.replies_done_dir / f"{outcome.safe_id}.json"
    assert done.exists()
    assert not (paths.replies_dir / f"{outcome.safe_id}.json").exists()

    # No mails/<safe_id>.md should be created (composed has no original mail)
    assert not (paths.mails_dir / f"{outcome.safe_id}.md").exists()

    # DB record exists with status=draft_created and imap_draft_uid=1234
    row = store.get_by_safe_id(outcome.safe_id)
    assert row is not None
    assert row["status"] == STATUS_DRAFT_CREATED
    assert row["imap_draft_uid"] == "1234"
    assert row["risk_level"] == "low"

    # The append call should have received mail_md_path=None (no In-Reply-To)
    assert fake.calls[0]["mail_md_path"] is None


def test_compose_rejects_invalid_email(tmp_path: Path, monkeypatch) -> None:
    paths = _make_paths(tmp_path)
    store = StateStore(tmp_path / "state.sqlite")
    config = _make_config()
    _patch_compose(monkeypatch)

    with pytest.raises(ComposeError, match="invalid email"):
        compose_draft(
            config, paths, store,
            to="not-an-email",
            subject="hi",
            body="ok",
        )


def test_compose_rejects_empty_fields(tmp_path: Path, monkeypatch) -> None:
    paths = _make_paths(tmp_path)
    store = StateStore(tmp_path / "state.sqlite")
    config = _make_config()
    _patch_compose(monkeypatch)

    for bad in ("", "   "):
        with pytest.raises(ComposeError):
            compose_draft(config, paths, store, to=bad, subject="x", body="y")
        with pytest.raises(ComposeError):
            compose_draft(config, paths, store, to="a@b.c", subject=bad, body="y")
        with pytest.raises(ComposeError):
            compose_draft(config, paths, store, to="a@b.c", subject="x", body=bad)


def test_compose_rejects_forbidden_phrase(tmp_path: Path, monkeypatch) -> None:
    paths = _make_paths(tmp_path)
    store = StateStore(tmp_path / "state.sqlite")
    config = _make_config()
    _patch_compose(monkeypatch)

    with pytest.raises(ComposeError, match="forbidden_phrase"):
        compose_draft(
            config, paths, store,
            to="bob@example.com",
            subject="hi",
            body="必ず対応します。よろしくお願いします。",
        )

    # On rejection the JSON should be in _rejected/ (not _done/)
    rejected = list(paths.replies_rejected_dir.glob("*.json"))
    assert len(rejected) == 1


def test_compose_rejects_high_risk(tmp_path: Path, monkeypatch) -> None:
    paths = _make_paths(tmp_path)
    store = StateStore(tmp_path / "state.sqlite")
    config = _make_config()
    _patch_compose(monkeypatch)

    with pytest.raises(ComposeError, match="risk_high"):
        compose_draft(
            config, paths, store,
            to="bob@example.com",
            subject="hi",
            body="ok",
            risk_level="high",
        )


def test_is_composed_safe_id() -> None:
    assert is_composed_safe_id("composed-abc123def456")
    assert not is_composed_safe_id("64448FD0-D460-4FBB-A824-A3652A8E9BF1_gmail.com")
