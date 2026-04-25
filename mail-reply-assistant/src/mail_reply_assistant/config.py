"""Configuration loader for ~/.mail-reply-assistant/config.yaml.

The file holds multiple accounts. `load_account_config(path, email)` returns
a per-account `Config` with the same shape as before, so downstream callers
(claude_runner, fetch_mail, validate_reply, etc.) don't need to know about
the multi-account structure.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import yaml


@dataclass(frozen=True)
class MailConfig:
    provider: str = "generic_imap"
    email: str = ""
    imap_host: str = ""
    imap_port: int = 993
    imap_ssl: bool = True
    inbox_folder: str = "INBOX"
    drafts_folder: str = "Drafts"


@dataclass(frozen=True)
class AgentConfig:
    max_emails_per_run: int = 10
    fetch_lookback_days: int = 7
    language: str = "ja"
    tone: str = "polite_concise"
    create_draft_for_low_risk_only: bool = True
    allow_high_risk_draft: bool = False
    allow_attachment_reading: bool = False
    body_max_chars: int = 20000


@dataclass(frozen=True)
class ClaudeConfig:
    command: str = "claude"
    use_print_mode: bool = True
    timeout_seconds: int = 300


@dataclass(frozen=True)
class LoggingConfig:
    level: str = "INFO"
    retain_days: int = 30


@dataclass(frozen=True)
class Config:
    mail: MailConfig = field(default_factory=MailConfig)
    agent: AgentConfig = field(default_factory=AgentConfig)
    claude: ClaudeConfig = field(default_factory=ClaudeConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)


@dataclass(frozen=True)
class AccountConfig:
    """One entry under `accounts:` in config.yaml."""

    email: str
    imap_host: str
    imap_port: int
    imap_ssl: bool
    inbox_folder: str
    drafts_folder: str
    label: Optional[str] = None
    agent: Optional[dict] = None
    claude: Optional[dict] = None
    logging: Optional[dict] = None


class ConfigError(Exception):
    pass


# ---------------------------------------------------------------------------
# YAML I/O
# ---------------------------------------------------------------------------


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise ConfigError(
            f"Config file not found at {path}. "
            "Run `mail-reply-assistant configure --account <email>` first."
        )
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ConfigError("config.yaml must contain a mapping at the top level")
    return raw


def _dump_yaml(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _account_to_dict(acc: AccountConfig) -> dict[str, Any]:
    out: dict[str, Any] = {
        "email": acc.email,
        "imap_host": acc.imap_host,
        "imap_port": acc.imap_port,
        "imap_ssl": acc.imap_ssl,
        "inbox_folder": acc.inbox_folder,
        "drafts_folder": acc.drafts_folder,
    }
    if acc.label:
        out["label"] = acc.label
    if acc.agent:
        out["agent"] = acc.agent
    if acc.claude:
        out["claude"] = acc.claude
    if acc.logging:
        out["logging"] = acc.logging
    return out


def _dict_to_account(d: dict[str, Any]) -> AccountConfig:
    return AccountConfig(
        email=d["email"],
        imap_host=d["imap_host"],
        imap_port=int(d.get("imap_port", 993)),
        imap_ssl=bool(d.get("imap_ssl", True)),
        inbox_folder=d.get("inbox_folder", "INBOX"),
        drafts_folder=d.get("drafts_folder", "Drafts"),
        label=d.get("label"),
        agent=d.get("agent"),
        claude=d.get("claude"),
        logging=d.get("logging"),
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def list_account_emails(path: Path) -> list[AccountConfig]:
    """Return all accounts (just the AccountConfig structs, not merged)."""
    raw = _load_yaml(path)
    accounts = raw.get("accounts") or []
    return [_dict_to_account(d) for d in accounts]


def load_account_config(path: Path, email: str) -> Config:
    """Load and merge config for a single account.

    Merge order: hardcoded defaults -> top-level `defaults:` -> per-account override.
    """
    raw = _load_yaml(path)
    accounts = raw.get("accounts") or []
    acc_dict = next((d for d in accounts if d.get("email") == email), None)
    if acc_dict is None:
        raise ConfigError(f"unknown account: {email}")

    defaults = raw.get("defaults") or {}
    agent_layer = {**(defaults.get("agent") or {}), **(acc_dict.get("agent") or {})}
    claude_layer = {**(defaults.get("claude") or {}), **(acc_dict.get("claude") or {})}
    logging_layer = {**(defaults.get("logging") or {}), **(acc_dict.get("logging") or {})}

    return Config(
        mail=MailConfig(
            provider="generic_imap",
            email=acc_dict["email"],
            imap_host=acc_dict["imap_host"],
            imap_port=int(acc_dict.get("imap_port", 993)),
            imap_ssl=bool(acc_dict.get("imap_ssl", True)),
            inbox_folder=acc_dict.get("inbox_folder", "INBOX"),
            drafts_folder=acc_dict.get("drafts_folder", "Drafts"),
        ),
        agent=AgentConfig(**_only_known(AgentConfig, agent_layer)),
        claude=ClaudeConfig(**_only_known(ClaudeConfig, claude_layer)),
        logging=LoggingConfig(**_only_known(LoggingConfig, logging_layer)),
    )


def add_or_replace_account(path: Path, account: AccountConfig) -> None:
    """Insert or replace an account by email. Preserves `defaults:` block."""
    raw: dict[str, Any] = {}
    if path.exists():
        raw = _load_yaml(path)
    accounts = list(raw.get("accounts") or [])
    accounts = [d for d in accounts if d.get("email") != account.email]
    accounts.append(_account_to_dict(account))
    raw["accounts"] = accounts
    if "defaults" not in raw:
        raw["defaults"] = {}
    _dump_yaml(path, raw)


def remove_account_from_config(path: Path, email: str) -> bool:
    """Remove an account by email. Returns True if something was removed."""
    if not path.exists():
        return False
    raw = _load_yaml(path)
    accounts = list(raw.get("accounts") or [])
    new = [d for d in accounts if d.get("email") != email]
    if len(new) == len(accounts):
        return False
    raw["accounts"] = new
    _dump_yaml(path, raw)
    return True


def _only_known(cls: type, data: dict[str, Any]) -> dict[str, Any]:
    fields = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
    return {k: v for k, v in data.items() if k in fields}
