"""Local edits to reply JSONs and re-validation orchestration.

Used by the MCP server. The editor never speaks to IMAP — it only mutates
files in workspace/replies/ and updates the SQLite state store. Re-validation
goes through the same `validate_reply.py` rules as the CLI.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from pydantic import ValidationError

from .config import Config
from .paths import UserPaths
from .reply_schema import Reply
from .state_store import (
    STATUS_DRAFT_CREATED,
    STATUS_GENERATED,
    STATUS_VALIDATED,
    STATUS_VALIDATION_FAILED,
    StateStore,
)
from .validate_reply import ValidationOutcome, load_forbidden_phrases, validate_reply_json


class DraftEditError(Exception):
    pass


def _summarize_validation_error(err: ValidationError) -> str:
    """One-line summary of the first few pydantic errors for user-facing messages."""
    parts = []
    for entry in err.errors()[:3]:
        loc = ".".join(str(p) for p in entry.get("loc", ()))
        msg = entry.get("msg", "invalid")
        parts.append(f"{loc}: {msg}")
    extra = "" if len(err.errors()) <= 3 else f" (+{len(err.errors()) - 3} more)"
    return "; ".join(parts) + extra


def _safe_load_reply(path: Path) -> Reply:
    """Load and pydantic-validate a reply JSON. Translates ValidationError into
    a `DraftEditError` so MCP / CLI callers see a readable, structured error
    instead of a raw pydantic stack trace. Use this anywhere you would have
    called `Reply.model_validate_json(path.read_text(...))` directly.
    """
    try:
        return Reply.model_validate_json(path.read_text(encoding="utf-8"))
    except ValidationError as e:
        raise DraftEditError(
            f"malformed reply JSON at {path.name}: {_summarize_validation_error(e)}"
        ) from e
    except (OSError, ValueError) as e:
        raise DraftEditError(f"could not read reply JSON at {path.name}: {e}") from e


@dataclass
class ReplyLocation:
    """Where the reply JSON currently lives, with the absolute path."""

    safe_id: str
    state: str  # "active", "rejected", "done", "missing"
    path: Optional[Path]


def locate_reply(paths: UserPaths, safe_id: str) -> ReplyLocation:
    active = paths.replies_dir / f"{safe_id}.json"
    rejected = paths.replies_rejected_dir / f"{safe_id}.json"
    done = paths.replies_done_dir / f"{safe_id}.json"
    if active.exists():
        return ReplyLocation(safe_id, "active", active)
    if rejected.exists():
        return ReplyLocation(safe_id, "rejected", rejected)
    if done.exists():
        return ReplyLocation(safe_id, "done", done)
    return ReplyLocation(safe_id, "missing", None)


def read_reply(paths: UserPaths, safe_id: str) -> Reply:
    loc = locate_reply(paths, safe_id)
    if loc.path is None:
        raise DraftEditError(f"reply not found: {safe_id}")
    return _safe_load_reply(loc.path)


def update_reply(
    paths: UserPaths,
    store: StateStore,
    safe_id: str,
    *,
    body: Optional[str] = None,
    subject: Optional[str] = None,
    to: Optional[str] = None,
    should_create_draft: Optional[bool] = None,
    risk_level: Optional[str] = None,
    requires_reply: Optional[bool] = None,
    category: Optional[str] = None,
    reason: Optional[str] = None,
    missing_information: Optional[list[str]] = None,
) -> Reply:
    """Apply a partial patch to a reply JSON and write it back.

    Refuses to edit drafts in `_done/` (already pushed to IMAP) — those must go
    through `imap_draft_replacer` to keep IMAP and local state aligned.
    """
    loc = locate_reply(paths, safe_id)
    if loc.path is None:
        raise DraftEditError(f"reply not found: {safe_id}")
    if loc.state == "done":
        raise DraftEditError(
            f"reply {safe_id} has already been pushed to IMAP; use replace_imap_draft instead"
        )

    current = _safe_load_reply(loc.path)
    patched = current.model_copy(
        update={
            k: v
            for k, v in {
                "body": body,
                "subject": subject,
                "to": to,
                "should_create_draft": should_create_draft,
                "risk_level": risk_level,
                "requires_reply": requires_reply,
                "category": category,
                "reason": reason,
                "missing_information": missing_information,
            }.items()
            if v is not None
        }
    )
    new_json = patched.model_dump_json(indent=2)
    target = paths.replies_dir / f"{safe_id}.json"
    paths.replies_dir.mkdir(parents=True, exist_ok=True)
    target.write_text(new_json + "\n", encoding="utf-8")

    # If this reply was previously rejected, pull it back into active replies/.
    if loc.state == "rejected":
        try:
            loc.path.unlink()
        except OSError:
            pass

    # Reset DB status to generated so revalidation runs explicitly.
    row = store.get_by_safe_id(safe_id)
    if row is not None:
        store.update_status(
            row["message_id"], STATUS_GENERATED, bump_edited_at=True
        )
    return patched


def revalidate(
    paths: UserPaths,
    store: StateStore,
    config: Config,
    safe_id: str,
) -> ValidationOutcome:
    loc = locate_reply(paths, safe_id)
    if loc.path is None or loc.state not in ("active", "rejected"):
        raise DraftEditError(f"reply not eligible for revalidation: {safe_id} ({loc.state})")
    if loc.state == "rejected":
        # Restore to active before validating, mirroring `restore_rejected`.
        active_path = paths.replies_dir / f"{safe_id}.json"
        loc.path.replace(active_path)
        loc = ReplyLocation(safe_id, "active", active_path)

    forbidden = load_forbidden_phrases(paths.policies_dir / "forbidden_phrases.yaml")
    mail_md_path = paths.mails_dir / f"{safe_id}.md"
    outcome = validate_reply_json(
        loc.path,
        mail_md_path,
        forbidden,
        allow_high_risk_draft=config.agent.allow_high_risk_draft,
    )

    row = store.get_by_safe_id(safe_id)
    if row is None:
        return outcome

    if outcome.ok:
        store.update_status(
            row["message_id"], STATUS_VALIDATED, risk_level=outcome.risk_level
        )
    else:
        rejected_path = paths.replies_rejected_dir / f"{safe_id}.json"
        paths.replies_rejected_dir.mkdir(parents=True, exist_ok=True)
        try:
            loc.path.replace(rejected_path)
        except OSError:
            pass
        store.update_status(
            row["message_id"], STATUS_VALIDATION_FAILED, risk_level=outcome.risk_level
        )
    return outcome


def restore_rejected(paths: UserPaths, store: StateStore, safe_id: str) -> Reply:
    rejected = paths.replies_rejected_dir / f"{safe_id}.json"
    if not rejected.exists():
        raise DraftEditError(f"no rejected reply for {safe_id}")
    target = paths.replies_dir / f"{safe_id}.json"
    paths.replies_dir.mkdir(parents=True, exist_ok=True)
    rejected.replace(target)
    row = store.get_by_safe_id(safe_id)
    if row is not None:
        store.update_status(row["message_id"], STATUS_GENERATED)
    return _safe_load_reply(target)


def get_validation_outcome_for(
    paths: UserPaths,
    config: Config,
    safe_id: str,
) -> ValidationOutcome:
    """Run validation without changing any state — used by `get_validation_outcome` tool."""
    loc = locate_reply(paths, safe_id)
    if loc.path is None:
        raise DraftEditError(f"reply not found: {safe_id}")
    forbidden = load_forbidden_phrases(paths.policies_dir / "forbidden_phrases.yaml")
    mail_md_path = paths.mails_dir / f"{safe_id}.md"
    return validate_reply_json(
        loc.path,
        mail_md_path,
        forbidden,
        allow_high_risk_draft=config.agent.allow_high_risk_draft,
    )
