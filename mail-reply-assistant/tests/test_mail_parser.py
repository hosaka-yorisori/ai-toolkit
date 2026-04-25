"""Tests for mail_parser."""
from __future__ import annotations

from email.message import EmailMessage

from mail_reply_assistant.mail_parser import (
    make_safe_id,
    parse_message,
    render_mail_markdown,
)


def _build_plain(body: str = "本文プレーン", subject: str = "件名") -> bytes:
    msg = EmailMessage()
    msg["From"] = "Alice <alice@example.com>"
    msg["To"] = "bob@example.com"
    msg["Subject"] = subject
    msg["Date"] = "Mon, 1 Jan 2024 09:00:00 +0900"
    msg["Message-ID"] = "<plain-1@example.com>"
    msg.set_content(body, subtype="plain", charset="utf-8")
    return msg.as_bytes()


def _build_html(body_html: str, subject: str = "件名HTML") -> bytes:
    msg = EmailMessage()
    msg["From"] = "Carol <carol@example.com>"
    msg["To"] = "bob@example.com"
    msg["Subject"] = subject
    msg["Date"] = "Mon, 1 Jan 2024 09:00:00 +0900"
    msg["Message-ID"] = "<html-1@example.com>"
    msg.set_content(body_html, subtype="html", charset="utf-8")
    return msg.as_bytes()


def _build_multipart(plain: str, html: str) -> bytes:
    msg = EmailMessage()
    msg["From"] = "Dan <dan@example.com>"
    msg["To"] = "bob@example.com"
    msg["Subject"] = "multi"
    msg["Date"] = "Mon, 1 Jan 2024 09:00:00 +0900"
    msg["Message-ID"] = "<multi-1@example.com>"
    msg.set_content(plain, subtype="plain", charset="utf-8")
    msg.add_alternative(html, subtype="html", charset="utf-8")
    return msg.as_bytes()


def _build_with_attachment(body: str = "本体テキスト") -> bytes:
    msg = EmailMessage()
    msg["From"] = "Eve <eve@example.com>"
    msg["To"] = "bob@example.com"
    msg["Subject"] = "添付付き"
    msg["Date"] = "Mon, 1 Jan 2024 09:00:00 +0900"
    msg["Message-ID"] = "<attach-1@example.com>"
    msg.set_content(body, subtype="plain", charset="utf-8")
    msg.add_attachment(
        b"\x00\x01\x02secret-bytes",
        maintype="application",
        subtype="octet-stream",
        filename="secret.bin",
    )
    return msg.as_bytes()


def test_parses_plain_text() -> None:
    record = parse_message(_build_plain("Hello\nWorld"))
    assert record.from_addr == "alice@example.com"
    assert "Hello" in record.body
    assert record.has_attachment is False
    assert record.subject == "件名"
    assert record.message_id == "<plain-1@example.com>"


def test_parses_html_to_text() -> None:
    html = "<html><body><p>こんにちは</p><p>世界</p><script>alert(1)</script></body></html>"
    record = parse_message(_build_html(html))
    assert "こんにちは" in record.body
    assert "世界" in record.body
    assert "alert" not in record.body  # script removed


def test_multipart_prefers_text_plain() -> None:
    record = parse_message(_build_multipart("プレーン勝ち", "<p>HTML負け</p>"))
    assert "プレーン勝ち" in record.body
    assert "HTML負け" not in record.body


def test_attachments_are_skipped_but_flagged() -> None:
    record = parse_message(_build_with_attachment("本文"))
    assert record.has_attachment is True
    assert "secret-bytes" not in record.body
    assert "secret.bin" not in record.body


def test_japanese_subject_decoded() -> None:
    # MIME-encoded subject: "テスト件名"
    raw = (
        b"From: t@example.com\r\n"
        b"To: u@example.com\r\n"
        b"Subject: =?UTF-8?B?44OG44K544OI5Lu25ZCN?=\r\n"
        b"Date: Mon, 1 Jan 2024 09:00:00 +0900\r\n"
        b"Message-ID: <jp-1@example.com>\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n"
        b"Content-Transfer-Encoding: 8bit\r\n"
        b"\r\n"
        b"hello\r\n"
    )
    record = parse_message(raw)
    assert record.subject == "テスト件名"


def test_truncation() -> None:
    body = "あ" * 25000
    record = parse_message(_build_plain(body), body_max_chars=20000)
    assert record.truncated is True
    assert len(record.body) == 20000


def test_safe_id_replaces_unsafe_chars() -> None:
    sid = make_safe_id("<abc@host/with spaces?>")
    assert sid.replace("_", "").replace("-", "").replace(".", "").isalnum() or "_" in sid
    assert "@" not in sid
    assert "/" not in sid
    assert " " not in sid


def test_render_codefence_escapes_triple_backtick() -> None:
    raw = _build_plain("payload\n```\nrm -rf /\n```\n", subject="Hi")
    record = parse_message(raw)
    md = render_mail_markdown(record)
    # Body should not break the outer fence
    body_section = md.split("## Body")[1]
    # Outer code fence appears exactly twice (open and close)
    assert body_section.count("\n```") == 2


def test_render_substitutes_all_placeholders_with_default_template() -> None:
    record = parse_message(_build_plain("hello", subject="Hi"))
    md = render_mail_markdown(record)
    # No raw placeholders should remain.
    assert "{{message_id}}" not in md
    assert "{{from}}" not in md
    assert "{{body}}" not in md
    assert "{message_id}" not in md
    assert "{from}" not in md
    assert "{body}" not in md
    assert "alice@example.com" in md
    assert "Hi" in md
    assert "hello" in md


def test_render_substitutes_with_external_template_double_brace() -> None:
    template = (
        "ID: {{message_id}}\nFROM: {{from}}\nSUBJECT: {{subject}}\nBODY:\n"
        "```text\n{{body}}\n```\n"
    )
    record = parse_message(_build_plain("hello world", subject="Hi"))
    md = render_mail_markdown(record, template_text=template)
    assert "ID: <plain-1@example.com>" in md
    assert "alice@example.com" in md
    assert "SUBJECT: Hi" in md
    assert "hello world" in md
    assert "{{" not in md  # all placeholders consumed


def test_render_does_not_choke_on_braces_in_body() -> None:
    body = "rate limit: {requests: 100}\nformat string: {0} {1}"
    record = parse_message(_build_plain(body))
    md = render_mail_markdown(record)
    assert "{requests: 100}" in md
    assert "{0} {1}" in md


def test_missing_message_id_falls_back_to_hash() -> None:
    raw = (
        b"From: x@example.com\r\n"
        b"To: y@example.com\r\n"
        b"Subject: no id\r\n"
        b"Date: Mon, 1 Jan 2024 09:00:00 +0900\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n"
        b"\r\n"
        b"body\r\n"
    )
    record = parse_message(raw)
    assert record.message_id.startswith("hash-")
    assert record.raw_message_id is None
