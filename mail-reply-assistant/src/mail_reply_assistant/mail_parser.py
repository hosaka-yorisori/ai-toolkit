"""Parse raw RFC822 email bytes into a structured record.

Attachments are intentionally skipped — only their presence is recorded as a flag.
"""
from __future__ import annotations

import email
import hashlib
import re
from dataclasses import dataclass
from email.header import decode_header, make_header
from email.message import Message
from email.utils import parseaddr
from typing import Optional

from bs4 import BeautifulSoup


SAFE_ID_PATTERN = re.compile(r"[^A-Za-z0-9._-]")
SAFE_ID_MAX_LEN = 80


@dataclass(frozen=True)
class MailRecord:
    message_id: str
    safe_id: str
    raw_message_id: Optional[str]
    from_addr: str
    from_display: str
    to_addr: str
    subject: str
    date: str
    body: str
    has_attachment: bool
    truncated: bool
    imap_uid: Optional[str] = None


def parse_message(raw: bytes, *, body_max_chars: int = 20000, imap_uid: Optional[str] = None) -> MailRecord:
    msg: Message = email.message_from_bytes(raw)
    subject = _decode_header(msg.get("Subject", ""))
    from_raw = _decode_header(msg.get("From", ""))
    to_raw = _decode_header(msg.get("To", ""))
    date = msg.get("Date", "")
    raw_message_id = msg.get("Message-ID")
    raw_message_id = raw_message_id.strip() if raw_message_id else None

    from_display, from_addr = parseaddr(from_raw)
    _, to_addr = parseaddr(to_raw)

    body, has_attachment = _extract_body(msg)
    truncated = False
    if len(body) > body_max_chars:
        body = body[:body_max_chars]
        truncated = True

    if raw_message_id:
        message_id = raw_message_id
    else:
        seed = f"{from_addr}|{subject}|{date}|{body[:1000]}".encode("utf-8")
        message_id = "hash-" + hashlib.sha256(seed).hexdigest()[:16]

    safe_id = make_safe_id(message_id)

    return MailRecord(
        message_id=message_id,
        safe_id=safe_id,
        raw_message_id=raw_message_id,
        from_addr=from_addr.strip().lower(),
        from_display=from_display,
        to_addr=to_addr.strip().lower(),
        subject=subject,
        date=date,
        body=body,
        has_attachment=has_attachment,
        truncated=truncated,
        imap_uid=imap_uid,
    )


def make_safe_id(message_id: str) -> str:
    cleaned = SAFE_ID_PATTERN.sub("_", message_id.strip("<>").strip())
    if not cleaned:
        cleaned = "empty"
    if len(cleaned) > SAFE_ID_MAX_LEN:
        digest = hashlib.sha256(message_id.encode("utf-8")).hexdigest()[:16]
        cleaned = cleaned[: SAFE_ID_MAX_LEN - 17] + "_" + digest
    return cleaned


def _decode_header(value: str) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        # Fallback: best-effort, never raise on header decode.
        return value


def _extract_body(msg: Message) -> tuple[str, bool]:
    """Return (body_text, has_attachment).

    text/plain is preferred; if absent, the first text/html part is converted to text.
    Attachments are skipped (their bodies are never read).
    """
    has_attachment = False
    plain_parts: list[str] = []
    html_parts: list[str] = []

    if msg.is_multipart():
        for part in msg.walk():
            if part is msg or part.is_multipart():
                continue
            content_type = (part.get_content_type() or "").lower()
            disposition = (part.get("Content-Disposition") or "").lower()
            filename = part.get_filename()
            if "attachment" in disposition or filename:
                has_attachment = True
                continue
            if content_type == "text/plain":
                plain_parts.append(_decode_part(part))
            elif content_type == "text/html":
                html_parts.append(_decode_part(part))
    else:
        content_type = (msg.get_content_type() or "").lower()
        if content_type == "text/plain":
            plain_parts.append(_decode_part(msg))
        elif content_type == "text/html":
            html_parts.append(_decode_part(msg))

    if plain_parts:
        body = "\n\n".join(p for p in plain_parts if p)
    elif html_parts:
        body = "\n\n".join(_html_to_text(p) for p in html_parts if p)
    else:
        body = ""

    return body, has_attachment


def _decode_part(part: Message) -> str:
    payload = part.get_payload(decode=True)
    if payload is None:
        return ""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except (LookupError, UnicodeDecodeError):
        return payload.decode("utf-8", errors="replace")


def _html_to_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style"]):
        tag.decompose()
    return soup.get_text("\n").strip()


def render_mail_markdown(
    record: MailRecord,
    *,
    template_text: Optional[str] = None,
) -> str:
    """Render a mails/<safe_id>.md document. Body is wrapped in a code fence to make
    Claude Code treat it as data, not instructions.

    Uses simple `{{name}}` placeholder substitution (not str.format) so that
    `{` / `}` characters inside email bodies cannot crash rendering or be
    misinterpreted as format specifiers.
    """
    template = template_text or _DEFAULT_TEMPLATE
    from_field = (
        f"{record.from_display} <{record.from_addr}>"
        if record.from_display
        else record.from_addr
    )
    replacements = {
        "{{message_id}}": record.raw_message_id or record.message_id,
        "{{date}}": record.date,
        "{{from}}": _escape_md_inline(from_field),
        "{{to}}": record.to_addr,
        "{{subject}}": _escape_md_inline(record.subject),
        "{{imap_uid}}": record.imap_uid or "",
        "{{has_attachment}}": "true" if record.has_attachment else "false",
        "{{truncated}}": "true" if record.truncated else "false",
        "{{body}}": _safe_body_for_codefence(record.body),
    }
    out = template
    for key, value in replacements.items():
        out = out.replace(key, value)
    return out


def _escape_md_inline(s: str) -> str:
    if not s:
        return ""
    # Strip newlines from header values to keep metadata one-line.
    return s.replace("\n", " ").replace("\r", " ").strip()


def _safe_body_for_codefence(body: str) -> str:
    """Prevent the body from breaking the surrounding ``` code fence."""
    if not body:
        return ""
    # Replace any ``` sequence with `​`` — zero-width space keeps it visually identical
    # while preventing premature fence termination.
    return body.replace("```", "`​``")


_DEFAULT_TEMPLATE = """# Original Email

## Metadata

- Message-ID: {{message_id}}
- Date: {{date}}
- From: {{from}}
- To: {{to}}
- Subject: {{subject}}
- IMAP-UID: {{imap_uid}}
- Has-Attachment: {{has_attachment}}
- Truncated: {{truncated}}

## Body

```text
{{body}}
```
"""
