"""Tests for validate_account_email — paths-layer defense in depth."""
from __future__ import annotations

from pathlib import Path

import pytest

from mail_reply_assistant.paths import UserPaths, validate_account_email


@pytest.mark.parametrize("bad", [
    "",
    "  ",
    "@",
    "@bar.com",
    "foo@",
    "foo",
    "a/b@example.com",
    "a@b/c.com",
    "a\\b@example.com",
    "a\nb@example.com",
    "a\rb@example.com",
    "a\x00b@example.com",
    ".foo@bar.com",
    "..@.",
    "foo@bar",      # no dot in domain
    "foo@@bar.com", # multiple @
])
def test_validate_account_email_rejects_unsafe(bad: str) -> None:
    with pytest.raises(ValueError):
        validate_account_email(bad)


@pytest.mark.parametrize("good", [
    "a@b.com",
    "info@acme.example.com",
    "user.name+tag@example.co.jp",
    "x@y.z",
])
def test_validate_account_email_accepts_normal(good: str) -> None:
    validate_account_email(good)  # should not raise


def test_userpaths_rejects_unsafe_account_email(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        UserPaths(root=tmp_path, account_email="a/b@x.com")


def test_userpaths_accepts_legacy_none(tmp_path: Path) -> None:
    p = UserPaths(root=tmp_path)  # account_email=None, no validation
    assert p.account_email is None
