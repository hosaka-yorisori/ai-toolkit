"""User-area path layout under ~/.mail-reply-assistant/.

Two modes:
  - Legacy: UserPaths(root) — workspace at root/workspace (used by existing tests
    and by the legacy-data guard).
  - Account: UserPaths(root, account_email="…") — workspace at
    root/accounts/<email>/workspace. This is what production code uses.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional


USER_ROOT_ENV = "MAIL_REPLY_ASSISTANT_HOME"
DEFAULT_USER_ROOT = Path.home() / ".mail-reply-assistant"

_UNSAFE_CHARS = frozenset("/\\\x00\n\r")


def validate_account_email(email: str) -> None:
    """Validate that *email* is safe to use as an account identifier.

    Raises ValueError with a human-readable message if the email is unsafe.
    This is intentionally simple (not RFC 5322 compliant) — the goal is to
    block path-traversal and shell-injection vectors, not to validate every
    valid email address format.
    """
    stripped = email.strip()
    if not stripped:
        raise ValueError("email must not be empty")
    if any(ch in stripped for ch in _UNSAFE_CHARS):
        raise ValueError(
            f"email contains unsafe characters (/, \\, NUL, or newline): {email!r}"
        )
    if stripped.startswith("."):
        raise ValueError(f"email must not start with '.': {email!r}")
    parts = stripped.split("@")
    if len(parts) != 2:
        raise ValueError(
            f"email must contain exactly one '@': {email!r}"
        )
    local, domain = parts
    if not local:
        raise ValueError(f"local part (before '@') must not be empty: {email!r}")
    if not domain:
        raise ValueError(f"domain part (after '@') must not be empty: {email!r}")
    if "." not in domain:
        raise ValueError(
            f"domain part must contain at least one '.': {email!r}"
        )


@dataclass(frozen=True)
class UserPaths:
    root: Path
    account_email: Optional[str] = None

    def __post_init__(self) -> None:
        if self.account_email is not None:
            validate_account_email(self.account_email)

    @property
    def _account_base(self) -> Path:
        if self.account_email is None:
            return self.root  # legacy mode
        return self.root / "accounts" / self.account_email

    @property
    def config_file(self) -> Path:
        # config.yaml is always at the root, shared across accounts.
        return self.root / "config.yaml"

    @property
    def state_db(self) -> Path:
        return self._account_base / "state.sqlite"

    @property
    def workspace(self) -> Path:
        return self._account_base / "workspace"

    @property
    def mails_dir(self) -> Path:
        return self.workspace / "mails"

    @property
    def replies_dir(self) -> Path:
        return self.workspace / "replies"

    @property
    def replies_rejected_dir(self) -> Path:
        return self.replies_dir / "_rejected"

    @property
    def replies_done_dir(self) -> Path:
        return self.replies_dir / "_done"

    @property
    def policies_dir(self) -> Path:
        return self.workspace / "policies"

    @property
    def templates_dir(self) -> Path:
        return self.workspace / "templates"

    @property
    def claude_md(self) -> Path:
        return self.workspace / "CLAUDE.md"

    @property
    def logs_dir(self) -> Path:
        return self._account_base / "logs"

    @property
    def app_log(self) -> Path:
        return self.logs_dir / "app.log"

    @property
    def lock_file(self) -> Path:
        return self._account_base / ".lock"

    def ensure(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self._account_base.mkdir(parents=True, exist_ok=True)
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.mails_dir.mkdir(parents=True, exist_ok=True)
        self.replies_dir.mkdir(parents=True, exist_ok=True)
        self.replies_rejected_dir.mkdir(parents=True, exist_ok=True)
        self.replies_done_dir.mkdir(parents=True, exist_ok=True)
        self.policies_dir.mkdir(parents=True, exist_ok=True)
        self.templates_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)


def user_paths(root: Optional[Path] = None, account_email: Optional[str] = None) -> UserPaths:
    import os

    if root is None:
        env = os.environ.get(USER_ROOT_ENV)
        root = Path(env).expanduser() if env else DEFAULT_USER_ROOT
    return UserPaths(root=root, account_email=account_email)


def app_root() -> Path:
    """Directory containing scaffold resources (CLAUDE.md / policies / templates).

    Two layouts are supported:
      - wheel install (uv tool install / pipx / pip): resources are bundled
        next to the package as `_resources/`.
      - editable / repo checkout: resources live at the repo root
        (parents[2] from this file).
    """
    here = Path(__file__).resolve()
    bundled = here.parent / "_resources"
    if (bundled / "CLAUDE.md").exists():
        return bundled
    return here.parents[2]
