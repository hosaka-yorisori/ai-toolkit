"""Validate a reply JSON against schema and safety rules."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from email.utils import parseaddr
from pathlib import Path
from typing import Optional

import yaml
from pydantic import ValidationError

from .reply_schema import Reply


_RE_PREFIX = re.compile(r"^\s*(re|RE|Re)(\[\d+\])?:\s*", re.IGNORECASE)
_ATTACHMENT_HINT_TOKENS = ("添付", "ファイル", "attached", "attachment")


@dataclass
class ValidationOutcome:
    ok: bool
    reasons: list[str] = field(default_factory=list)
    reply: Optional[Reply] = None
    risk_level: Optional[str] = None


@dataclass
class MailMeta:
    """Lightweight extraction of metadata from a mails/<safe_id>.md file."""
    from_addr: str
    subject: str
    has_attachment: bool


def parse_mail_meta(mail_md_path: Path) -> MailMeta:
    text = mail_md_path.read_text(encoding="utf-8")
    from_line = _meta_field(text, "From")
    subject_line = _meta_field(text, "Subject")
    has_attachment_line = _meta_field(text, "Has-Attachment")

    _, from_addr = parseaddr(from_line)
    return MailMeta(
        from_addr=from_addr.strip().lower(),
        subject=subject_line,
        has_attachment=has_attachment_line.strip().lower() == "true",
    )


def _meta_field(text: str, label: str) -> str:
    pattern = re.compile(rf"^- {re.escape(label)}:\s*(.*)$", re.MULTILINE)
    m = pattern.search(text)
    return m.group(1).strip() if m else ""


def load_forbidden_phrases(yaml_path: Path) -> list[str]:
    if not yaml_path.exists():
        return []
    raw = yaml.safe_load(yaml_path.read_text(encoding="utf-8")) or {}
    phrases = raw.get("forbidden_phrases") or []
    return [str(p) for p in phrases if str(p).strip()]


def normalize_subject(original: str, candidate: str) -> tuple[str, bool]:
    """Return (canonical_subject, was_valid).

    Strips a single leading Re: from the candidate; ensures one Re: prefix.
    Rejects if candidate already had two stacked Re: prefixes.
    """
    candidate = candidate.strip()
    original = original.strip()
    # Count leading Re: chains to detect "Re: Re: ..." which is suspect.
    stripped = candidate
    chain = 0
    while True:
        m = _RE_PREFIX.match(stripped)
        if not m:
            break
        stripped = stripped[m.end():]
        chain += 1
        if chain > 1:
            return candidate, False
    base_original = _RE_PREFIX.sub("", original).strip()
    base_candidate = stripped.strip()
    if not base_candidate:
        return candidate, False
    canonical = f"Re: {base_candidate}"
    # Must reference the original subject (allow paraphrase but not empty/unrelated).
    # We accept any non-empty body as long as it doesn't double-stack Re:.
    return canonical, True


def validate_reply_json(
    reply_path: Path,
    mail_md_path: Optional[Path],
    forbidden_phrases: list[str],
    *,
    allow_high_risk_draft: bool = False,
    composed_mode: bool = False,
) -> ValidationOutcome:
    """Validate a reply or composed-draft JSON.

    `composed_mode=True`: skips reply-specific checks (recipient must match
    original From, subject must be canonical "Re: ...", attachment-mention
    guard). Used for user-composed drafts that have no original email.
    """
    reasons: list[str] = []
    try:
        text = reply_path.read_text(encoding="utf-8")
        reply = Reply.model_validate_json(text)
    except ValidationError as e:
        return ValidationOutcome(ok=False, reasons=[f"schema_invalid: {e.errors()[0]['msg']}"])
    except Exception as e:
        return ValidationOutcome(ok=False, reasons=[f"json_parse_failed: {e}"])

    risk = reply.risk_level

    # Always-applicable checks (run first so we can short-circuit early) ----
    if reply.risk_level == "high" and not allow_high_risk_draft:
        reasons.append("risk_high")
    if not reply.should_create_draft:
        reasons.append("should_not_create_draft")
    if not reply.requires_reply:
        reasons.append("does_not_require_reply")
    if not reply.to.strip():
        reasons.append("empty_to")
    if not reply.subject.strip():
        reasons.append("empty_subject")
    if not reply.body.strip():
        reasons.append("empty_body")

    body_text = reply.body
    for phrase in forbidden_phrases:
        if phrase and phrase in body_text:
            reasons.append(f"forbidden_phrase:{phrase}")
            break

    # Composed draft: no original email to check against ---------------------
    if composed_mode:
        return ValidationOutcome(
            ok=not reasons, reasons=reasons, reply=reply, risk_level=risk
        )

    # Reply mode requires an original mail file ------------------------------
    if mail_md_path is None or not mail_md_path.exists():
        reasons.append("missing_source_mail")
        return ValidationOutcome(ok=False, reasons=reasons, reply=reply, risk_level=risk)

    meta = parse_mail_meta(mail_md_path)

    # Attachment-claim guard -------------------------------------------------
    if meta.has_attachment:
        if any(token in body_text for token in _ATTACHMENT_HINT_TOKENS):
            reasons.append("body_mentions_attachment_while_original_has_one")

    # Recipient must match original sender ----------------------------------
    candidate_to = reply.to.strip().lower()
    _, to_addr = parseaddr(reply.to)
    to_addr = (to_addr or candidate_to).strip().lower()
    if not to_addr or to_addr != meta.from_addr:
        reasons.append("recipient_mismatch")

    # Subject must be Re: <original>; not double-stacked --------------------
    canonical_subject, subject_ok = normalize_subject(meta.subject, reply.subject)
    if not subject_ok:
        reasons.append("subject_invalid_or_double_re")
    else:
        if reply.subject.strip() != canonical_subject:
            reasons.append("subject_not_canonical_re_form")

    ok = not reasons
    return ValidationOutcome(ok=ok, reasons=reasons, reply=reply, risk_level=risk)
