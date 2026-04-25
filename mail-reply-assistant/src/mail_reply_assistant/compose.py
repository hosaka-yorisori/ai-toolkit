"""User-composed (non-reply) draft creation.

The CLI/Claude pipeline focuses on REPLIES to fetched mails. This module
covers the inverse: a user (via MCP) decides to draft a brand-new email.
The output still goes only to IMAP Drafts; SMTP is never invoked.

Composed drafts:
  - have safe_id like `composed-<12hex>`
  - have a synthetic Message-ID `composed-<safe_id>` recorded in the DB
  - have NO entry under `mails/` (the validator detects this and runs in
    composed-mode, skipping recipient/subject/attachment checks)
  - go straight to `replies/_done/<safe_id>.json` once APPENDed
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass
from email.utils import parseaddr
from pathlib import Path
from typing import Optional

from .config import Config
from .create_imap_draft import append_draft_to_imap
from .paths import UserPaths
from .reply_schema import Reply
from .secrets import get_password
from .state_store import (
    STATUS_DRAFT_CREATED,
    StateStore,
)
from .validate_reply import load_forbidden_phrases, validate_reply_json


COMPOSED_PREFIX = "composed-"


class ComposeError(Exception):
    pass


@dataclass
class ComposeOutcome:
    safe_id: str
    imap_uid: Optional[str]
    reply: Reply


def _gen_safe_id() -> str:
    return f"{COMPOSED_PREFIX}{secrets.token_hex(6)}"


def _is_valid_email(addr: str) -> bool:
    _, parsed = parseaddr(addr or "")
    return "@" in parsed and "." in parsed.split("@", 1)[1]


def compose_draft(
    config: Config,
    paths: UserPaths,
    store: StateStore,
    *,
    to: str,
    subject: str,
    body: str,
    category: str = "composed",
    risk_level: str = "low",
) -> ComposeOutcome:
    """Compose a brand-new draft and APPEND it to the IMAP Drafts folder."""
    paths.ensure()

    if not to.strip():
        raise ComposeError("to is required")
    if not _is_valid_email(to):
        raise ComposeError(f"invalid email address: {to!r}")
    if not subject.strip():
        raise ComposeError("subject is required")
    if not body.strip():
        raise ComposeError("body is required")
    if risk_level not in {"low", "medium", "high"}:
        raise ComposeError(f"invalid risk_level: {risk_level!r}")

    safe_id = _gen_safe_id()
    synthetic_message_id = f"<{safe_id}@local>"

    reply = Reply(
        source_file="composed",
        original_message_id=synthetic_message_id,
        requires_reply=True,
        risk_level=risk_level,  # type: ignore[arg-type]
        category=category,
        should_create_draft=True,
        reason="User-composed draft via MCP",
        missing_information=[],
        to=to.strip(),
        subject=subject.strip(),
        body=body,
    )

    # Write to active replies/ so we can validate via the same path used by
    # the reply pipeline. The forbidden-phrase / empty-field / risk checks
    # apply; the recipient/subject/attachment checks are skipped because we
    # pass composed_mode=True.
    active_path = paths.replies_dir / f"{safe_id}.json"
    active_path.write_text(reply.model_dump_json(indent=2) + "\n", encoding="utf-8")

    forbidden = load_forbidden_phrases(paths.policies_dir / "forbidden_phrases.yaml")
    outcome = validate_reply_json(
        active_path,
        mail_md_path=None,
        forbidden_phrases=forbidden,
        allow_high_risk_draft=config.agent.allow_high_risk_draft,
        composed_mode=True,
    )
    if not outcome.ok:
        # Move to _rejected/ so the user can fix and revalidate.
        rejected = paths.replies_rejected_dir / f"{safe_id}.json"
        paths.replies_rejected_dir.mkdir(parents=True, exist_ok=True)
        active_path.replace(rejected)
        raise ComposeError(
            f"composed draft failed validation: {outcome.reasons}"
        )

    # APPEND to IMAP Drafts.
    password = get_password(config.mail.email)
    new_uid = append_draft_to_imap(config, reply, mail_md_path=None, password=password)

    # Persist DB record + move JSON to _done/.
    store.insert_fetched(
        message_id=synthetic_message_id,
        imap_uid=None,
        from_addr="",  # composed drafts have no incoming sender
        subject_hash="",
        safe_id=safe_id,
        has_attachment=False,
    )
    store.update_status(
        synthetic_message_id,
        STATUS_DRAFT_CREATED,
        imap_draft_uid=new_uid,
        risk_level=reply.risk_level,
    )
    done_path = paths.replies_done_dir / f"{safe_id}.json"
    paths.replies_done_dir.mkdir(parents=True, exist_ok=True)
    active_path.replace(done_path)

    return ComposeOutcome(safe_id=safe_id, imap_uid=new_uid, reply=reply)


def is_composed_safe_id(safe_id: str) -> bool:
    return safe_id.startswith(COMPOSED_PREFIX)
