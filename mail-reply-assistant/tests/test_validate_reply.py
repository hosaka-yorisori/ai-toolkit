"""Tests for validate_reply."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from mail_reply_assistant.validate_reply import (
    load_forbidden_phrases,
    normalize_subject,
    validate_reply_json,
)


FORBIDDEN = [
    "必ず対応します",
    "絶対に",
    "返金します",
    "添付を確認しました",
    "添付ファイルを拝見しました",
]


def _write_mail_md(tmp_path: Path, *, from_addr: str = "alice@example.com",
                   subject: str = "問い合わせの件",
                   has_attachment: bool = False) -> Path:
    md = f"""# Original Email

## Metadata

- Message-ID: <abc@example.com>
- Date: Mon, 1 Jan 2024 09:00:00 +0900
- From: Alice <{from_addr}>
- To: bob@example.com
- Subject: {subject}
- IMAP-UID: 42
- Has-Attachment: {'true' if has_attachment else 'false'}
- Truncated: false

## Body

```text
ご連絡ありがとうございます。
```
"""
    p = tmp_path / "abc.md"
    p.write_text(md, encoding="utf-8")
    return p


def _good_reply(**overrides) -> dict:
    base = {
        "source_file": "mails/abc.md",
        "original_message_id": "<abc@example.com>",
        "requires_reply": True,
        "risk_level": "low",
        "category": "inquiry",
        "should_create_draft": True,
        "reason": "通常の問い合わせのため返信下書きを作成。",
        "missing_information": [],
        "to": "alice@example.com",
        "subject": "Re: 問い合わせの件",
        "body": "ご連絡ありがとうございます。\n確認のうえ折り返しご連絡いたします。",
    }
    base.update(overrides)
    return base


def _write_reply(tmp_path: Path, payload: dict) -> Path:
    p = tmp_path / "abc.json"
    p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return p


def test_low_risk_passes(tmp_path: Path) -> None:
    mail = _write_mail_md(tmp_path)
    reply = _write_reply(tmp_path, _good_reply())
    outcome = validate_reply_json(reply, mail, FORBIDDEN)
    assert outcome.ok, outcome.reasons


def test_high_risk_rejected(tmp_path: Path) -> None:
    mail = _write_mail_md(tmp_path)
    reply = _write_reply(tmp_path, _good_reply(risk_level="high"))
    outcome = validate_reply_json(reply, mail, FORBIDDEN)
    assert not outcome.ok
    assert "risk_high" in outcome.reasons


def test_should_not_create_draft_rejected(tmp_path: Path) -> None:
    mail = _write_mail_md(tmp_path)
    reply = _write_reply(tmp_path, _good_reply(should_create_draft=False))
    outcome = validate_reply_json(reply, mail, FORBIDDEN)
    assert not outcome.ok
    assert "should_not_create_draft" in outcome.reasons


def test_forbidden_phrase_rejected(tmp_path: Path) -> None:
    mail = _write_mail_md(tmp_path)
    bad_body = "必ず対応します。よろしくお願いします。"
    reply = _write_reply(tmp_path, _good_reply(body=bad_body))
    outcome = validate_reply_json(reply, mail, FORBIDDEN)
    assert not outcome.ok
    assert any(r.startswith("forbidden_phrase:") for r in outcome.reasons)


def test_recipient_mismatch_rejected(tmp_path: Path) -> None:
    mail = _write_mail_md(tmp_path, from_addr="alice@example.com")
    reply = _write_reply(tmp_path, _good_reply(to="evil@attacker.example"))
    outcome = validate_reply_json(reply, mail, FORBIDDEN)
    assert not outcome.ok
    assert "recipient_mismatch" in outcome.reasons


def test_empty_body_rejected(tmp_path: Path) -> None:
    mail = _write_mail_md(tmp_path)
    reply = _write_reply(tmp_path, _good_reply(body="   "))
    outcome = validate_reply_json(reply, mail, FORBIDDEN)
    assert not outcome.ok
    assert "empty_body" in outcome.reasons


def test_attachment_mention_rejected_when_original_has_attachment(tmp_path: Path) -> None:
    mail = _write_mail_md(tmp_path, has_attachment=True)
    reply = _write_reply(
        tmp_path,
        _good_reply(body="添付ファイルを拝見しました。"),
    )
    outcome = validate_reply_json(reply, mail, FORBIDDEN)
    assert not outcome.ok
    # Both forbidden phrase + attachment mention triggers
    assert any("forbidden_phrase" in r or "body_mentions_attachment" in r for r in outcome.reasons)


def test_subject_double_re_rejected(tmp_path: Path) -> None:
    mail = _write_mail_md(tmp_path)
    reply = _write_reply(tmp_path, _good_reply(subject="Re: Re: 問い合わせの件"))
    outcome = validate_reply_json(reply, mail, FORBIDDEN)
    assert not outcome.ok
    assert any("subject" in r for r in outcome.reasons)


def test_subject_must_have_re_prefix(tmp_path: Path) -> None:
    mail = _write_mail_md(tmp_path)
    reply = _write_reply(tmp_path, _good_reply(subject="問い合わせの件"))
    outcome = validate_reply_json(reply, mail, FORBIDDEN)
    assert not outcome.ok
    assert any("subject" in r for r in outcome.reasons)


def test_normalize_subject_passes_canonical_re() -> None:
    canonical, ok = normalize_subject("Hello", "Re: Hello")
    assert ok
    assert canonical == "Re: Hello"


def test_normalize_subject_rejects_double_re() -> None:
    canonical, ok = normalize_subject("Hello", "Re: Re: Hello")
    assert not ok


def test_load_forbidden_phrases(tmp_path: Path) -> None:
    yml = tmp_path / "f.yaml"
    yml.write_text("forbidden_phrases:\n  - 絶対に\n  - 返金します\n", encoding="utf-8")
    out = load_forbidden_phrases(yml)
    assert "絶対に" in out
    assert "返金します" in out
