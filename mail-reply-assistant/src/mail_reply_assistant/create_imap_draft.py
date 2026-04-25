"""Build RFC822 messages from validated replies and APPEND them to the IMAP Drafts folder.

This module never sends mail. It only constructs RFC822 bytes and asks the IMAP
server to store them as drafts (with the \\Draft flag).
"""
from __future__ import annotations

from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path
from typing import Optional

from .config import Config
from .imap_client import ImapClient
from .reply_schema import Reply
from .validate_reply import parse_mail_meta


@dataclass
class DraftBuildResult:
    raw: bytes
    subject: str


def build_draft_bytes(
    *,
    config: Config,
    reply: Reply,
    in_reply_to_message_id: str | None,
    original_subject: str,
) -> DraftBuildResult:
    msg = EmailMessage()
    msg["From"] = config.mail.email
    msg["To"] = reply.to.strip()
    msg["Subject"] = reply.subject.strip()
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid()
    if in_reply_to_message_id:
        msg["In-Reply-To"] = in_reply_to_message_id
        msg["References"] = in_reply_to_message_id
    msg["X-Mail-Reply-Assistant"] = "draft"
    msg.set_content(reply.body, subtype="plain", charset="utf-8")
    return DraftBuildResult(raw=msg.as_bytes(), subject=msg["Subject"])


def append_draft_to_imap(
    config: Config,
    reply: Reply,
    mail_md_path: Optional[Path],
    password: str,
) -> Optional[str]:
    """APPEND the reply to IMAP Drafts. Returns the new IMAP UID (best-effort).

    `mail_md_path=None` (or a path that doesn't exist) signals a composed (non-
    reply) draft — no In-Reply-To/References headers are added.
    """
    if mail_md_path is not None and mail_md_path.exists():
        meta = parse_mail_meta(mail_md_path)
        original_message_id = _read_message_id(mail_md_path)
        original_subject = meta.subject
    else:
        original_message_id = None
        original_subject = ""
    built = build_draft_bytes(
        config=config,
        reply=reply,
        in_reply_to_message_id=original_message_id,
        original_subject=original_subject,
    )
    with ImapClient(
        host=config.mail.imap_host,
        port=config.mail.imap_port,
        email_addr=config.mail.email,
        password=password,
        use_ssl=config.mail.imap_ssl,
    ) as client:
        client.ensure_folder_exists(config.mail.drafts_folder)
        return client.append_draft(config.mail.drafts_folder, built.raw)


def _read_message_id(mail_md_path: Path) -> str | None:
    text = mail_md_path.read_text(encoding="utf-8")
    for line in text.splitlines():
        if line.startswith("- Message-ID:"):
            value = line.split(":", 1)[1].strip()
            if value.startswith("hash-") or not value:
                return None
            return value
    return None
