"""Replace and delete IMAP drafts that this tool previously created.

Uses APPEND + STORE \\Deleted + EXPUNGE rather than IMAP REPLACE (RFC 8508)
because server support is uneven. SMTP is never invoked.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from pydantic import ValidationError

from .config import Config
from .create_imap_draft import build_draft_bytes, _read_message_id
from .imap_client import IMAPCommandError, IMAPFolderError, ImapClient
from .logger import get_logger
from .paths import UserPaths
from .reply_schema import Reply
from .secrets import get_password
from .state_store import (
    STATUS_DRAFT_CREATED,
    STATUS_DRAFT_DELETED,
    StateStore,
)
from .validate_reply import (
    load_forbidden_phrases,
    parse_mail_meta,
    validate_reply_json,
)


class ImapDraftReplaceError(Exception):
    pass


@dataclass
class ReplaceOutcome:
    ok: bool
    old_uid: Optional[str]
    new_uid: Optional[str]
    note: Optional[str] = None


def replace_imap_draft(
    config: Config,
    paths: UserPaths,
    store: StateStore,
    safe_id: str,
    *,
    body: Optional[str] = None,
    subject: Optional[str] = None,
) -> ReplaceOutcome:
    """Edit a previously-created IMAP draft.

    Steps: read current done JSON → apply patch → revalidate → APPEND new
    version → STORE \\Deleted on old UID → EXPUNGE → update DB.
    """
    logger = get_logger()
    done_path = paths.replies_done_dir / f"{safe_id}.json"
    mail_path = paths.mails_dir / f"{safe_id}.md"
    if not done_path.exists():
        raise ImapDraftReplaceError(
            f"no done reply for {safe_id}; use update_reply for active replies"
        )

    is_composed = not mail_path.exists()

    row = store.get_by_safe_id(safe_id)
    if row is None:
        raise ImapDraftReplaceError(f"no DB record for {safe_id}")
    old_uid = row["imap_draft_uid"]

    try:
        current = Reply.model_validate_json(done_path.read_text(encoding="utf-8"))
    except ValidationError as e:
        raise ImapDraftReplaceError(
            f"malformed reply JSON at {done_path.name}: {e.errors()[0]['msg']}"
        ) from e
    patched = current.model_copy(
        update={
            k: v
            for k, v in {"body": body, "subject": subject}.items()
            if v is not None
        }
    )

    # Validate the patched reply. Composed drafts skip the recipient/subject
    # checks that require an original mail; the forbidden-phrase / empty /
    # risk checks always apply.
    forbidden = load_forbidden_phrases(paths.policies_dir / "forbidden_phrases.yaml")
    tmp = done_path.with_suffix(".json.tmp")
    tmp.write_text(patched.model_dump_json(indent=2) + "\n", encoding="utf-8")
    try:
        outcome = validate_reply_json(
            tmp,
            mail_md_path=None if is_composed else mail_path,
            forbidden_phrases=forbidden,
            allow_high_risk_draft=config.agent.allow_high_risk_draft,
            composed_mode=is_composed,
        )
        if not outcome.ok:
            raise ImapDraftReplaceError(
                f"patched reply failed validation: {outcome.reasons}"
            )
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass

    if is_composed:
        original_message_id = None
        original_subject = ""
    else:
        meta = parse_mail_meta(mail_path)
        original_message_id = _read_message_id(mail_path)
        original_subject = meta.subject
    built = build_draft_bytes(
        config=config,
        reply=patched,
        in_reply_to_message_id=original_message_id,
        original_subject=original_subject,
    )

    password = get_password(config.mail.email)

    new_uid: Optional[str] = None
    note: Optional[str] = None
    with ImapClient(
        host=config.mail.imap_host,
        port=config.mail.imap_port,
        email_addr=config.mail.email,
        password=password,
        use_ssl=config.mail.imap_ssl,
    ) as client:
        client.ensure_folder_exists(config.mail.drafts_folder)
        new_uid = client.append_draft(config.mail.drafts_folder, built.raw)
        if old_uid:
            try:
                client.store_deleted(config.mail.drafts_folder, old_uid)
                client.expunge()
            except (IMAPCommandError, IMAPFolderError) as e:
                # The user may have manually deleted the old draft from their mail
                # app between create_draft and replace. We still applied the new
                # version; just log and continue.
                logger.warning(
                    "imap_uid_missing safe_id=%s old_uid=%s err=%s",
                    safe_id,
                    _mask_uid(old_uid),
                    type(e).__name__,
                )
                note = "old_uid_already_gone"

    # Persist the patched JSON only after IMAP succeeded.
    done_path.write_text(patched.model_dump_json(indent=2) + "\n", encoding="utf-8")
    store.update_status(
        row["message_id"],
        STATUS_DRAFT_CREATED,
        imap_draft_uid=new_uid,
        bump_edited_at=True,
    )
    logger.info(
        "imap_draft_replaced safe_id=%s old_uid=%s new_uid=%s",
        safe_id,
        _mask_uid(old_uid),
        _mask_uid(new_uid),
    )
    return ReplaceOutcome(ok=True, old_uid=old_uid, new_uid=new_uid, note=note)


def delete_imap_draft(
    config: Config,
    paths: UserPaths,
    store: StateStore,
    safe_id: str,
) -> ReplaceOutcome:
    """Delete the IMAP draft for `safe_id` (local _done/ JSON kept)."""
    logger = get_logger()
    row = store.get_by_safe_id(safe_id)
    if row is None:
        raise ImapDraftReplaceError(f"no DB record for {safe_id}")
    old_uid = row["imap_draft_uid"]
    if not old_uid:
        raise ImapDraftReplaceError(f"no recorded IMAP UID for {safe_id}")

    password = get_password(config.mail.email)
    with ImapClient(
        host=config.mail.imap_host,
        port=config.mail.imap_port,
        email_addr=config.mail.email,
        password=password,
        use_ssl=config.mail.imap_ssl,
    ) as client:
        client.ensure_folder_exists(config.mail.drafts_folder)
        try:
            client.store_deleted(config.mail.drafts_folder, old_uid)
            client.expunge()
        except (IMAPCommandError, IMAPFolderError) as e:
            raise ImapDraftReplaceError(f"failed to delete draft: {e}") from e

    store.update_status(
        row["message_id"],
        STATUS_DRAFT_DELETED,
        imap_draft_uid=None,
        bump_edited_at=True,
    )
    logger.info(
        "imap_draft_deleted safe_id=%s old_uid=%s",
        safe_id,
        _mask_uid(old_uid),
    )
    return ReplaceOutcome(ok=True, old_uid=old_uid, new_uid=None)


def _mask_uid(uid: Optional[str]) -> str:
    """Return only the last 4 characters of a UID for log safety."""
    if not uid:
        return "-"
    if len(uid) <= 4:
        return "***"
    return "***" + uid[-4:]
