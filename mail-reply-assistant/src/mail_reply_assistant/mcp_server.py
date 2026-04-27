"""MCP stdio server for reviewing and editing mail-reply-assistant drafts.

Exposes read-only tools to inspect mails and replies, local edit tools to
modify reply JSONs, and IMAP-affecting tools to push edits to the server's
Drafts folder. SMTP is never invoked.

Run via the `mail-reply-assistant-mcp` entry point. Configure your MCP client
(Claude Code or Claude Desktop) to launch this command via stdio.
"""
from __future__ import annotations

from dataclasses import asdict
from typing import Any, Optional

from mcp.server.fastmcp import FastMCP

from . import compose, draft_editor, imap_draft_replacer
from .config import (
    ConfigError,
    list_account_emails,
    load_account_config,
)
from .imap_client import (
    IMAPAuthError,
    IMAPCommandError,
    IMAPConnectionError,
    IMAPFolderError,
    ImapClient,
)
from .locking import WorkspaceBusy, workspace_lock
from .logger import setup_logging
from .paths import user_paths
from .reply_schema import Reply
from .secrets import SecretError, get_password
from .state_store import StateStore


SERVER_NAME = "mail-reply-assistant"
mcp = FastMCP(SERVER_NAME)


def _ctx(account: str) -> tuple[Any, Any, StateStore]:
    """Per-call: resolve the per-account config, paths, and state store.

    Reloads on every call so config edits take effect immediately and so each
    tool invocation gets a fresh logger setup with the account's log path.
    """
    paths_root = user_paths()
    paths = user_paths(account_email=account)
    config = load_account_config(paths_root.config_file, account)  # validate first
    paths.ensure()
    setup_logging(paths.app_log, config.logging.level, config.logging.retain_days)
    return config, paths, StateStore(paths.state_db)


def _row_to_dict(row) -> dict[str, Any]:
    if row is None:
        return {}
    return {k: row[k] for k in row.keys()}


# --------------------------------------------------------------------------- #
# Read-only tools                                                             #
# --------------------------------------------------------------------------- #


@mcp.tool()
def list_accounts() -> list[dict[str, Any]]:
    """List all accounts registered in config.yaml.

    Returns minimal info (email, label) only — IMAP hosts, ports, and
    passwords are not exposed via this tool.
    """
    paths_root = user_paths()
    if not paths_root.config_file.exists():
        return []
    accounts = list_account_emails(paths_root.config_file)
    return [{"email": a.email, "label": a.label} for a in accounts]


@mcp.tool()
def list_mails(
    account: str,
    status: Optional[list[str]] = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """List processed mails (newest first), optionally filtered by status.

    `account` is the email address of the registered account whose data
    should be queried. Status values: fetched, generated, validated,
    draft_created, draft_deleted, validation_failed, error, skipped. With no
    `status` filter, returns ALL processed mails (including draft_created);
    pass `status=["fetched","generated","validated","validation_failed","error"]`
    for a "pending only" view. Each row includes `safe_id`, `from_addr`,
    `subject_hash`, `status`, `risk_level`, timestamps, and `imap_draft_uid`
    (masked if present).
    """
    try:
        _, _, store = _ctx(account)
    except ConfigError as e:
        return [{"error": str(e)}]
    rows: list[dict[str, Any]]
    if status:
        rows = []
        for s in status:
            rows.extend(_row_to_dict(r) for r in store.get_by_status(s))
    else:
        rows = [_row_to_dict(r) for r in store.list_all()]
    rows = rows[:limit]
    for r in rows:
        if r.get("imap_draft_uid"):
            r["imap_draft_uid"] = _mask_uid(r["imap_draft_uid"])
        r["account"] = account
    return rows


@mcp.tool()
def get_mail(account: str, safe_id: str) -> dict[str, Any]:
    """Return the original mail (Markdown body + metadata) for a safe_id.

    `account` is the email address of the registered account whose data
    should be queried.
    """
    try:
        _, paths, store = _ctx(account)
    except ConfigError as e:
        return {"error": str(e)}
    md_path = paths.mails_dir / f"{safe_id}.md"
    if not md_path.exists():
        return {"account": account, "error": f"mail not found: {safe_id}"}
    row = store.get_by_safe_id(safe_id)
    return {
        "account": account,
        "safe_id": safe_id,
        "markdown": md_path.read_text(encoding="utf-8"),
        "db_record": _mask_record(_row_to_dict(row)),
    }


@mcp.tool()
def get_reply(account: str, safe_id: str) -> dict[str, Any]:
    """Return the current reply JSON (active, rejected, or done) for a safe_id.

    `account` is the email address of the registered account whose data
    should be queried.
    """
    try:
        _, paths, store = _ctx(account)
    except ConfigError as e:
        return {"error": str(e)}
    loc = draft_editor.locate_reply(paths, safe_id)
    if loc.path is None:
        return {"account": account, "error": f"reply not found: {safe_id}", "state": "missing"}
    try:
        reply = draft_editor._safe_load_reply(loc.path)
    except draft_editor.DraftEditError as e:
        return {
            "account": account,
            "safe_id": safe_id,
            "state": loc.state,
            "error": "malformed_reply_json",
            "details": str(e),
            "hint": "Use quarantine_malformed(account, safe_id) to move it to _rejected/.",
        }
    row = store.get_by_safe_id(safe_id)
    return {
        "account": account,
        "safe_id": safe_id,
        "state": loc.state,
        "reply": reply.model_dump(),
        "db_record": _mask_record(_row_to_dict(row)),
    }


@mcp.tool()
def get_validation_outcome(account: str, safe_id: str) -> dict[str, Any]:
    """Run validation on the current reply JSON and return reasons (read-only).

    `account` is the email address of the registered account whose data
    should be queried.
    """
    try:
        config, paths, _ = _ctx(account)
    except ConfigError as e:
        return {"error": str(e)}
    try:
        outcome = draft_editor.get_validation_outcome_for(paths, config, safe_id)
    except draft_editor.DraftEditError as e:
        return {"account": account, "error": str(e)}
    return {
        "account": account,
        "ok": outcome.ok,
        "reasons": outcome.reasons,
        "risk_level": outcome.risk_level,
    }


@mcp.tool()
def list_imap_drafts(account: str, limit: int = 20) -> list[dict[str, Any]]:
    """List drafts in the IMAP Drafts folder (any source).

    `account` is the email address of the registered account whose IMAP
    Drafts folder should be queried. For each draft, attempts to resolve the
    corresponding local `safe_id` so you can pass it to `replace_imap_draft`
    / `update_reply`. Resolution uses two strategies in order:
      1. The draft's IMAP UID matches a recorded `imap_draft_uid` in our DB.
      2. The draft's `In-Reply-To` header matches a known original Message-ID.

    `safe_id` is `null` when the draft was not created by this tool (e.g.,
    composed manually in the mail app) or pre-dates UID tracking.
    """
    try:
        config, _, store = _ctx(account)
    except ConfigError as e:
        return [{"error": str(e)}]
    try:
        password = get_password(config.mail.email)
    except SecretError as e:
        return [{"account": account, "error": str(e)}]
    with ImapClient(
        host=config.mail.imap_host,
        port=config.mail.imap_port,
        email_addr=config.mail.email,
        password=password,
        use_ssl=config.mail.imap_ssl,
    ) as client:
        try:
            client.ensure_folder_exists(config.mail.drafts_folder)
            uids = client.search_drafts(config.mail.drafts_folder)
        except (IMAPConnectionError, IMAPAuthError, IMAPFolderError, IMAPCommandError) as e:
            return [{"account": account, "error": str(e)}]
        # Most recent last; reverse so newest first.
        results = []
        for uid in reversed(uids[-limit:]):
            try:
                summary = client.fetch_summary(config.mail.drafts_folder, uid)
                summary["uid_masked"] = _mask_uid(summary["uid"])
                summary["safe_id"] = _resolve_safe_id(store, summary)
                summary["account"] = account
                results.append(summary)
            except IMAPCommandError as e:
                results.append(
                    {"account": account, "uid": uid, "uid_masked": _mask_uid(uid), "error": str(e)}
                )
        return results


def _resolve_safe_id(store: StateStore, summary: dict[str, Any]) -> Optional[str]:
    """Best-effort lookup: UID first, then In-Reply-To."""
    uid = summary.get("uid")
    if uid:
        match = store.find_safe_id_by_imap_draft_uid(uid)
        if match:
            return match
    in_reply_to = summary.get("in_reply_to")
    if in_reply_to:
        match = store.find_safe_id_by_original_message_id(in_reply_to)
        if match:
            # Backfill the imap_draft_uid so future lookups are O(1) by UID
            # and so `replace_imap_draft` knows which old UID to EXPUNGE.
            row = store.get_by_safe_id(match)
            if row is not None and not row["imap_draft_uid"] and uid:
                store.set_imap_draft_uid(row["message_id"], uid)
            return match
    return None


@mcp.tool()
def list_folders(account: str) -> dict[str, Any]:
    """List all IMAP folders/mailboxes on the server.

    `account` is the email address of the registered account whose IMAP
    server should be queried. Returns the configured `inbox` and `drafts`
    folder names alongside the full folder list, so you can verify the
    configuration matches what the server exposes.
    """
    try:
        config, _, _ = _ctx(account)
    except ConfigError as e:
        return {"error": str(e)}
    try:
        password = get_password(config.mail.email)
    except SecretError as e:
        return {"account": account, "error": str(e)}
    with ImapClient(
        host=config.mail.imap_host,
        port=config.mail.imap_port,
        email_addr=config.mail.email,
        password=password,
        use_ssl=config.mail.imap_ssl,
    ) as client:
        try:
            folders = client.list_folders()
        except (IMAPConnectionError, IMAPAuthError, IMAPCommandError) as e:
            return {"account": account, "error": str(e)}
    return {
        "account": account,
        "host": config.mail.imap_host,
        "configured_inbox": config.mail.inbox_folder,
        "configured_drafts": config.mail.drafts_folder,
        "folders": folders,
    }


@mcp.tool()
def read_imap_draft(account: str, imap_uid: str) -> dict[str, Any]:
    """Return the full body of an IMAP draft by UID.

    `account` is the email address of the registered account whose IMAP
    server should be queried.
    """
    try:
        config, _, _ = _ctx(account)
    except ConfigError as e:
        return {"error": str(e)}
    try:
        password = get_password(config.mail.email)
    except SecretError as e:
        return {"account": account, "error": str(e)}
    with ImapClient(
        host=config.mail.imap_host,
        port=config.mail.imap_port,
        email_addr=config.mail.email,
        password=password,
        use_ssl=config.mail.imap_ssl,
    ) as client:
        try:
            client.ensure_folder_exists(config.mail.drafts_folder)
            raw = client.fetch_by_uid(config.mail.drafts_folder, imap_uid)
        except (IMAPConnectionError, IMAPAuthError, IMAPFolderError, IMAPCommandError) as e:
            return {"account": account, "error": str(e)}
    from .mail_parser import parse_message

    record = parse_message(raw)
    return {
        "account": account,
        "uid_masked": _mask_uid(imap_uid),
        "from": record.from_addr,
        "subject": record.subject,
        "date": record.date,
        "body": record.body,
        "has_attachment": record.has_attachment,
    }


# --------------------------------------------------------------------------- #
# Local edit tools (no IMAP)                                                  #
# --------------------------------------------------------------------------- #


@mcp.tool()
def update_reply(
    account: str,
    safe_id: str,
    body: Optional[str] = None,
    subject: Optional[str] = None,
    to: Optional[str] = None,
    should_create_draft: Optional[bool] = None,
    risk_level: Optional[str] = None,
    requires_reply: Optional[bool] = None,
    category: Optional[str] = None,
    reason: Optional[str] = None,
    missing_information: Optional[list[str]] = None,
) -> dict[str, Any]:
    """Patch fields of an active or rejected reply JSON.

    `account` is the email address of the registered account whose data
    should be updated. Refuses if the reply has already been pushed to IMAP
    (use `replace_imap_draft` instead). Resets DB status to `generated` so
    you can follow up with `revalidate_reply`.
    """
    try:
        _, paths, store = _ctx(account)
    except ConfigError as e:
        return {"error": str(e)}
    try:
        with workspace_lock(paths.lock_file):
            patched = draft_editor.update_reply(
                paths,
                store,
                safe_id,
                body=body,
                subject=subject,
                to=to,
                should_create_draft=should_create_draft,
                risk_level=risk_level,
                requires_reply=requires_reply,
                category=category,
                reason=reason,
                missing_information=missing_information,
            )
    except WorkspaceBusy as e:
        return {"account": account, "error": str(e)}
    except draft_editor.DraftEditError as e:
        return {"account": account, "error": str(e)}
    return {"account": account, "ok": True, "reply": patched.model_dump()}


@mcp.tool()
def revalidate_reply(account: str, safe_id: str) -> dict[str, Any]:
    """Re-run validation on a reply, moving it between active/_rejected/.

    `account` is the email address of the registered account whose data
    should be revalidated.
    """
    try:
        config, paths, store = _ctx(account)
    except ConfigError as e:
        return {"error": str(e)}
    try:
        with workspace_lock(paths.lock_file):
            outcome = draft_editor.revalidate(paths, store, config, safe_id)
    except WorkspaceBusy as e:
        return {"account": account, "error": str(e)}
    except draft_editor.DraftEditError as e:
        return {"account": account, "error": str(e)}
    return {
        "account": account,
        "ok": outcome.ok,
        "reasons": outcome.reasons,
        "risk_level": outcome.risk_level,
    }


@mcp.tool()
def restore_rejected(account: str, safe_id: str) -> dict[str, Any]:
    """Pull a previously-rejected reply back to active state for editing.

    `account` is the email address of the registered account whose data
    should be restored.
    """
    try:
        _, paths, store = _ctx(account)
    except ConfigError as e:
        return {"error": str(e)}
    try:
        with workspace_lock(paths.lock_file):
            reply = draft_editor.restore_rejected(paths, store, safe_id)
    except WorkspaceBusy as e:
        return {"account": account, "error": str(e)}
    except draft_editor.DraftEditError as e:
        return {"account": account, "error": str(e)}
    return {"account": account, "ok": True, "reply": reply.model_dump()}


# --------------------------------------------------------------------------- #
# IMAP-affecting tools (external side effects)                                #
# --------------------------------------------------------------------------- #


@mcp.tool()
def create_draft(account: str, safe_id: str) -> dict[str, Any]:
    """APPEND a validated reply to the IMAP Drafts folder.

    `account` is the email address of the registered account that should
    own the new IMAP draft. The reply must currently be in `validated`
    state. Records the new IMAP UID in the state DB so future calls to
    `replace_imap_draft` can find it.
    """
    try:
        config, paths, store = _ctx(account)
    except ConfigError as e:
        return {"error": str(e)}
    from .create_imap_draft import append_draft_to_imap
    from .state_store import STATUS_DRAFT_CREATED

    row = store.get_by_safe_id(safe_id)
    if row is None:
        return {"account": account, "error": f"no DB record for {safe_id}"}
    active = paths.replies_dir / f"{safe_id}.json"
    mail = paths.mails_dir / f"{safe_id}.md"
    if not active.exists():
        return {"account": account, "error": f"reply not in active state for {safe_id}"}

    # Schema-validate before fetching credentials or acquiring the lock — a
    # malformed reply should fail fast with a clear hint, even if the user
    # hasn't set up the keyring yet for this account.
    try:
        reply = draft_editor._safe_load_reply(active)
    except draft_editor.DraftEditError as e:
        return {
            "account": account,
            "error": "malformed_reply_json",
            "details": str(e),
            "hint": "Use quarantine_malformed(account, safe_id) to move it to _rejected/.",
        }

    try:
        password = get_password(config.mail.email)
    except SecretError as e:
        return {"account": account, "error": str(e)}

    try:
        with workspace_lock(paths.lock_file):
            new_uid = append_draft_to_imap(config, reply, mail, password)
            done = paths.replies_done_dir / f"{safe_id}.json"
            paths.replies_done_dir.mkdir(parents=True, exist_ok=True)
            active.replace(done)
            store.update_status(
                row["message_id"],
                STATUS_DRAFT_CREATED,
                imap_draft_uid=new_uid,
            )
    except WorkspaceBusy as e:
        return {"account": account, "error": str(e)}
    except (IMAPConnectionError, IMAPAuthError, IMAPFolderError, IMAPCommandError) as e:
        return {"account": account, "error": f"imap_failed: {e}"}
    return {"account": account, "ok": True, "imap_uid_masked": _mask_uid(new_uid)}


@mcp.tool()
def compose_draft(
    account: str,
    to: str,
    subject: str,
    body: str,
    risk_level: str = "low",
    category: str = "composed",
) -> dict[str, Any]:
    """Create a brand-new draft (NOT a reply) and APPEND it to IMAP Drafts.

    `account` is the email address of the registered account that should
    own the new draft. Use this when you want to start a fresh email
    thread, not respond to a fetched mail. The draft goes through the same
    forbidden-phrase / empty-field / risk-level checks as replies, but
    recipient/subject-canonical checks are skipped (no original to compare
    against).

    Returns the assigned `safe_id` (with `composed-` prefix) so you can later
    pass it to `replace_imap_draft` for revisions or `delete_imap_draft` for
    cleanup.

    Hard rules unchanged: SMTP is never invoked; the draft only goes to IMAP
    Drafts; the user must manually send from their mail app.
    """
    try:
        config, paths, store = _ctx(account)
    except ConfigError as e:
        return {"error": str(e)}
    try:
        with workspace_lock(paths.lock_file):
            outcome = compose.compose_draft(
                config,
                paths,
                store,
                to=to,
                subject=subject,
                body=body,
                risk_level=risk_level,
                category=category,
            )
    except WorkspaceBusy as e:
        return {"account": account, "error": str(e)}
    except compose.ComposeError as e:
        return {"account": account, "error": str(e)}
    except SecretError as e:
        return {"account": account, "error": str(e)}
    except (IMAPConnectionError, IMAPAuthError, IMAPFolderError, IMAPCommandError) as e:
        return {"account": account, "error": f"imap_failed: {e}"}
    return {
        "account": account,
        "ok": True,
        "safe_id": outcome.safe_id,
        "imap_uid_masked": _mask_uid(outcome.imap_uid),
        "reply": outcome.reply.model_dump(),
    }


@mcp.tool()
def replace_imap_draft(
    account: str,
    safe_id: str,
    body: Optional[str] = None,
    subject: Optional[str] = None,
) -> dict[str, Any]:
    """Edit an already-pushed IMAP draft.

    `account` is the email address of the registered account that owns the
    draft. APPENDs the new version, marks the old UID \\Deleted, then
    EXPUNGEs. Re-validates the patched reply before touching IMAP.
    """
    try:
        config, paths, store = _ctx(account)
    except ConfigError as e:
        return {"error": str(e)}
    try:
        with workspace_lock(paths.lock_file):
            outcome = imap_draft_replacer.replace_imap_draft(
                config, paths, store, safe_id, body=body, subject=subject
            )
    except WorkspaceBusy as e:
        return {"account": account, "error": str(e)}
    except imap_draft_replacer.ImapDraftReplaceError as e:
        return {"account": account, "error": str(e)}
    except (IMAPConnectionError, IMAPAuthError, IMAPFolderError, IMAPCommandError) as e:
        return {"account": account, "error": f"imap_failed: {e}"}
    return {
        "account": account,
        "ok": outcome.ok,
        "old_uid_masked": _mask_uid(outcome.old_uid),
        "new_uid_masked": _mask_uid(outcome.new_uid),
        "note": outcome.note,
    }


@mcp.tool()
def delete_imap_draft(account: str, safe_id: str) -> dict[str, Any]:
    """Delete the IMAP draft for safe_id (local _done JSON is preserved).

    `account` is the email address of the registered account that owns the
    draft.
    """
    try:
        config, paths, store = _ctx(account)
    except ConfigError as e:
        return {"error": str(e)}
    try:
        with workspace_lock(paths.lock_file):
            outcome = imap_draft_replacer.delete_imap_draft(
                config, paths, store, safe_id
            )
    except WorkspaceBusy as e:
        return {"account": account, "error": str(e)}
    except imap_draft_replacer.ImapDraftReplaceError as e:
        return {"account": account, "error": str(e)}
    except (IMAPConnectionError, IMAPAuthError, IMAPFolderError, IMAPCommandError) as e:
        return {"account": account, "error": f"imap_failed: {e}"}
    return {"account": account, "ok": outcome.ok, "old_uid_masked": _mask_uid(outcome.old_uid)}


@mcp.tool()
def retry_errors(account: str) -> dict[str, Any]:
    """Reset every `error` row back to `fetched` so the next CLI `generate`
    re-processes them.

    `account` is the email address of the registered account whose state DB
    should be touched. Returns the number of rows reset. This tool only
    flips status — it does not invoke Claude or touch IMAP. After calling
    it, run `mail-reply-assistant generate --account <email>` (or
    `run-once`) to actually regenerate the replies.
    """
    try:
        _, paths, store = _ctx(account)
    except ConfigError as e:
        return {"error": str(e)}
    try:
        with workspace_lock(paths.lock_file):
            reset = store.reset_errors_to_fetched()
    except WorkspaceBusy as e:
        return {"account": account, "error": str(e)}
    return {"account": account, "ok": True, "reset_count": reset}


@mcp.tool()
def quarantine_malformed(account: str, safe_id: str) -> dict[str, Any]:
    """Move a malformed (schema-invalid) reply JSON to _rejected/ and mark
    its DB row `validation_failed`.

    Use this when `get_reply` / `get_validation_outcome` / `update_reply`
    returns `error: "malformed_reply_json"` for a safe_id. After quarantine,
    you can re-fetch + re-generate via the CLI to try again, or leave the
    quarantined file for manual inspection in `_rejected/`.

    Operates on `replies/<safe_id>.json` (active state). If the JSON has
    already been moved (e.g. to `_done/`), this tool does nothing.
    """
    from .state_store import STATUS_VALIDATION_FAILED

    try:
        _, paths, store = _ctx(account)
    except ConfigError as e:
        return {"error": str(e)}
    try:
        with workspace_lock(paths.lock_file):
            active = paths.replies_dir / f"{safe_id}.json"
            if not active.exists():
                return {
                    "account": account,
                    "ok": False,
                    "error": f"no active reply for {safe_id} (check _rejected/ or _done/)",
                }
            paths.replies_rejected_dir.mkdir(parents=True, exist_ok=True)
            target = paths.replies_rejected_dir / f"{safe_id}.json"
            active.replace(target)
            row = store.get_by_safe_id(safe_id)
            if row is not None:
                store.update_status(row["message_id"], STATUS_VALIDATION_FAILED)
    except WorkspaceBusy as e:
        return {"account": account, "error": str(e)}
    return {
        "account": account,
        "ok": True,
        "safe_id": safe_id,
        "moved_to": "_rejected/",
    }


# --------------------------------------------------------------------------- #
# Helpers                                                                     #
# --------------------------------------------------------------------------- #


def _mask_uid(uid: Optional[str]) -> str:
    if not uid:
        return "-"
    if len(uid) <= 4:
        return "***"
    return "***" + uid[-4:]


def _mask_record(record: dict[str, Any]) -> dict[str, Any]:
    if not record:
        return {}
    out = dict(record)
    if out.get("imap_draft_uid"):
        out["imap_draft_uid"] = _mask_uid(out["imap_draft_uid"])
    if out.get("imap_uid"):
        out["imap_uid"] = _mask_uid(out["imap_uid"])
    return out


def main() -> None:
    """Console-script entry point. Runs the FastMCP server over stdio."""
    mcp.run()


if __name__ == "__main__":
    main()
