"""Fetch unprocessed mails from IMAP into ~/.mail-reply-assistant/workspace/mails/."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Optional

from .config import Config
from .imap_client import ImapClient
from .logger import get_logger, domain_of, short_hash
from .mail_parser import parse_message, render_mail_markdown
from .paths import UserPaths
from .secrets import get_password
from .state_store import StateStore, STATUS_FETCHED, STATUS_ERROR


@dataclass
class FetchResult:
    fetched: int
    skipped: int
    errors: int


def fetch_mails(config: Config, paths: UserPaths, store: StateStore) -> FetchResult:
    logger = get_logger()
    paths.ensure()
    template_text = (paths.templates_dir / "mail_markdown_template.md").read_text(encoding="utf-8") \
        if (paths.templates_dir / "mail_markdown_template.md").exists() else None

    password = get_password(config.mail.email)
    fetched_count = 0
    skipped_count = 0
    error_count = 0

    with ImapClient(
        host=config.mail.imap_host,
        port=config.mail.imap_port,
        email_addr=config.mail.email,
        password=password,
        use_ssl=config.mail.imap_ssl,
    ) as client:
        client.ensure_folder_exists(config.mail.drafts_folder)
        client.select(config.mail.inbox_folder, readonly=True)
        nums = client.search_since(config.agent.fetch_lookback_days)
        # Process newest-first. Most servers return ascending UIDs; reverse for recent-first.
        nums = list(reversed(nums))
        budget = config.agent.max_emails_per_run

        for num in nums:
            if fetched_count >= budget:
                break
            try:
                raw, uid = client.fetch_message(num)
                record = parse_message(
                    raw,
                    body_max_chars=config.agent.body_max_chars,
                    imap_uid=uid,
                )
            except Exception as e:
                logger.exception("fetch_parse_failed", extra={"error_type": type(e).__name__})
                error_count += 1
                continue

            if store.is_processed(record.message_id):
                skipped_count += 1
                continue

            try:
                md_path = paths.mails_dir / f"{record.safe_id}.md"
                md_path.write_text(
                    render_mail_markdown(record, template_text=template_text),
                    encoding="utf-8",
                )
                subject_hash = hashlib.sha256(record.subject.encode("utf-8")).hexdigest()[:16]
                store.insert_fetched(
                    message_id=record.message_id,
                    imap_uid=record.imap_uid,
                    from_addr=record.from_addr,
                    subject_hash=subject_hash,
                    safe_id=record.safe_id,
                    has_attachment=record.has_attachment,
                )
                logger.info(
                    "fetched message_id_hash=%s from_domain=%s status=%s",
                    short_hash(record.message_id),
                    domain_of(record.from_addr),
                    STATUS_FETCHED,
                )
                fetched_count += 1
            except Exception as e:
                logger.exception("fetch_write_failed", extra={"error_type": type(e).__name__})
                error_count += 1

    return FetchResult(fetched=fetched_count, skipped=skipped_count, errors=error_count)
